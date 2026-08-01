"""Microphone capture: PortAudio callback thread to asyncio, in fixed frames.

Owns exactly one hard problem: the audio callback runs on a real-time thread that
must never block, while everything downstream is asyncio. The bridge is a bounded
queue plus ``call_soon_threadsafe`` -- never a lock, never an await, never an
allocation-heavy path inside the callback.

Dropping under back-pressure is deliberate. A late frame is worse than a missing
one: the VAD reads time from frame counts, so blocking the callback to preserve
audio would skew every timing decision downstream and eventually glitch the
device itself.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from types import TracebackType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # collections.abc.Buffer is 3.12+, and this project targets 3.11.
    from typing_extensions import Buffer

logger = logging.getLogger(__name__)

# ~2 seconds at 20 ms. Deep enough for a scheduling hiccup, shallow enough that a
# stalled consumer is noticed rather than silently accumulating stale audio.
DEFAULT_QUEUE_FRAMES = 100


class AudioUnavailable(Exception):
    """No usable input device, or PortAudio is not installed."""


class Microphone:
    """Yields fixed-size PCM frames from the default (or chosen) input device.

    16-bit mono at the configured rate, which is what both ``webrtcvad`` and
    ElevenLabs want, so no resampling happens anywhere in the pipeline.
    """

    def __init__(
        self,
        *,
        sample_rate: int = 16_000,
        frame_ms: int = 20,
        device: str | int | None = None,
        queue_frames: int = DEFAULT_QUEUE_FRAMES,
    ) -> None:
        self._sample_rate = sample_rate
        self._frame_samples = int(sample_rate * frame_ms / 1000)
        self._device = device
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=queue_frames)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stream: object | None = None
        self._dropped = 0

    @property
    def dropped(self) -> int:
        """Frames lost to back-pressure. Non-zero means a consumer is too slow."""
        return self._dropped

    async def start(self) -> None:
        """Open the device and begin filling the queue.

        Raises:
            AudioUnavailable: PortAudio missing, or no usable input device.
        """
        if self._stream is not None:
            return
        try:
            import sounddevice
        except (ImportError, OSError) as exc:
            # OSError here is PortAudio failing to load, which is a packaging
            # problem on the user's machine rather than a bug.
            raise AudioUnavailable(
                f"audio input unavailable ({exc}); install jarvis[voice] and libportaudio"
            ) from exc

        self._loop = asyncio.get_running_loop()
        try:
            stream = sounddevice.RawInputStream(
                samplerate=self._sample_rate,
                blocksize=self._frame_samples,
                device=self._device,
                dtype="int16",
                channels=1,
                callback=self._on_frame,
            )
            stream.start()
        except Exception as exc:
            raise AudioUnavailable(f"cannot open the microphone: {exc}") from exc
        self._stream = stream

    def _on_frame(self, indata: Buffer, frames: int, time: object, status: object) -> None:
        """PortAudio callback. Real-time thread: no awaits, no locks, no I/O."""
        if status:
            logger.debug("audio input status: %s", status)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        # bytes() copies out of PortAudio's buffer, which it reuses immediately.
        loop.call_soon_threadsafe(self._offer, bytes(indata))

    def _offer(self, frame: bytes) -> None:
        """Enqueue from the event loop thread, dropping rather than blocking."""
        try:
            self._queue.put_nowait(frame)
        except asyncio.QueueFull:
            self._dropped += 1
            if self._dropped % 50 == 1:
                logger.warning("microphone queue full, dropped %d frames", self._dropped)

    async def frames(self) -> AsyncIterator[bytes]:
        """Yield frames until :meth:`stop` is called."""
        while self._stream is not None or not self._queue.empty():
            try:
                yield await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except TimeoutError:
                # Periodic wake-up so a stopped stream ends the iteration rather
                # than waiting forever on a device that will send nothing more.
                continue

    async def stop(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            for method in ("stop", "close"):
                try:
                    getattr(stream, method)()
                except Exception:  # pragma: no cover - device teardown noise
                    logger.debug("microphone %s() failed", method, exc_info=True)

    async def __aenter__(self) -> Microphone:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.stop()
