"""The voice loop: microphone to committed prompt, and agent text to speech.

Owns the wiring the four voice modules deliberately do not know about each other
through. Everything leaves as an event on the bus (ADR-0005): nothing here calls
a provider or a UI.

The local VAD is the single authority on when an utterance ends. Its commit is
what puts a ``VoiceText(is_final=True)`` on the bus, and that -- not a key press
-- is what eventually reaches an agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from jarvis.core.config import Config
from jarvis.core.events import (
    AudioLevel,
    EventBus,
    ProviderOutput,
    TtsEnd,
    TtsStart,
    VoiceStart,
    VoiceStop,
    VoiceText,
)
from jarvis.voice.capture import AudioUnavailable, Microphone
from jarvis.voice.stt import ScribeStt, SttError
from jarvis.voice.tts import ElevenTts, SentenceBuffer, TtsError
from jarvis.voice.vad import VadEvent, VadMachine, VadSettings, load_strategy, rms

logger = logging.getLogger(__name__)


class VoiceSession:
    """Runs the capture -> VAD -> STT pipeline and the TTS output path."""

    def __init__(self, config: Config, bus: EventBus) -> None:
        self._config = config
        self._bus = bus
        self._mic = Microphone(
            sample_rate=config.audio.sample_rate,
            frame_ms=config.vad.frame_ms,
            device=config.audio.input_device,
        )
        self._vad = VadMachine(
            VadSettings(
                frame_ms=config.vad.frame_ms,
                sample_rate=config.audio.sample_rate,
                silence_ms=config.vad.silence_ms,
                min_speech_ms=config.vad.min_speech_ms,
            ),
            load_strategy(config.vad.aggressiveness),
        )
        self._stt = ScribeStt(
            sample_rate=config.audio.sample_rate,
            model=config.stt.model,
            language=config.stt.language,
        )
        self._tts = ElevenTts(voice=config.tts.voice, model=config.tts.model)
        self._speech = SentenceBuffer()
        self._muted = not config.tts.enabled
        # Ctrl+S. Disarming keeps the socket and the microphone open but stops
        # forwarding: tearing the session down and rebuilding it would cost a
        # reconnection every time someone silences the room for a phone call.
        self._armed = True
        self._tasks: list[asyncio.Task[None]] = []

    # -- input ------------------------------------------------------------- #

    async def start(self) -> None:
        """Open the microphone and the transcription socket.

        Raises:
            AudioUnavailable: no usable input device.
            SttError: transcription is unusable (no key, no route).
        """
        await self._mic.start()
        try:
            await self._stt.connect()
        except SttError:
            await self._mic.stop()
            raise
        self._tasks = [
            asyncio.create_task(self._capture_loop(), name="voice:capture"),
            asyncio.create_task(self._transcript_loop(), name="voice:transcripts"),
        ]

    async def _capture_loop(self) -> None:
        """Gate each frame through the VAD, forwarding only speech."""
        async for frame in self._mic.frames():
            self._bus.publish(AudioLevel(rms=rms(frame)))
            if not self._armed:
                # The vu-meter still moves, so it is visibly a mute and not a
                # dead microphone. Nothing is uploaded and no utterance can end.
                continue
            speaking = self._vad.state.value != "silence"

            for event in self._vad.push(frame):
                if event is VadEvent.STARTED:
                    speaking = True
                    self._bus.publish(VoiceStart())
                    # Barge-in: the user talking outranks anything we are saying.
                    await self._tts.stop()
                elif event is VadEvent.COMMIT:
                    self._bus.publish(VoiceStop())
                    await self._stt.commit()
                elif event is VadEvent.DISCARDED:
                    # A cough. Commit anyway so the server drops its segment
                    # instead of prepending it to the next real sentence.
                    self._bus.publish(VoiceStop())
                    await self._stt.commit()

            if speaking:
                # Only speech crosses the network: silence is neither paid for
                # nor uploaded (ADR-0003).
                await self._stt.send_audio(frame)

    @property
    def armed(self) -> bool:
        return self._armed

    async def toggle_armed(self) -> bool:
        """``Ctrl+S``. Returns the new state.

        Disarming mid-sentence commits what was already captured rather than
        abandoning it: the words crossed the network, and leaving the VAD in
        SPEECH would prepend them to whatever is said after rearming.
        """
        self._armed = not self._armed
        if not self._armed:
            for event in self._vad.flush():
                if event is not VadEvent.DISCARDED:
                    self._bus.publish(VoiceStop())
                await self._stt.commit()
        return self._armed

    async def _transcript_loop(self) -> None:
        """Publish partials for display, finals for sending."""
        try:
            async for item in self._stt.transcripts():
                self._bus.publish(VoiceText(text=item.text, is_final=item.final))
        except SttError as exc:
            logger.warning("transcription stopped: %s", exc)

    # -- output ------------------------------------------------------------ #

    async def say(self, text: str) -> None:
        """Speak ``text`` now, unless muted."""
        if self._muted or not text.strip():
            return
        try:
            self._bus.publish(TtsStart(text=text))
            await self._tts.speak(text)
        except TtsError as exc:
            self._report_mute(str(exc))
            return
        # A refusal surfaces inside the synthesis task, so it is not raised here.
        # Reported once, then muted: repeating a subscription error for every
        # sentence of a long answer would bury the answer itself.
        failure = getattr(self._tts, "failure", None)
        if failure:
            self._report_mute(failure)

    def _report_mute(self, reason: str) -> None:
        """Announce that the voice is gone, without taking the session with it."""
        self._bus.publish(TtsEnd(interrupted=True))
        if not self._muted:
            self._muted = True
            logger.warning("speech synthesis unavailable, muting: %s", reason)
            self._bus.publish(
                ProviderOutput(
                    provider_id="jarvis", text=f"[voice off: {reason}]", channel="log"
                )
            )

    async def feed_agent_text(self, chunk: str) -> None:
        """Accumulate streamed agent output, speaking it sentence by sentence."""
        for sentence in self._speech.feed(chunk):
            await self.say(sentence)

    async def flush_agent_text(self) -> None:
        """Speak whatever is left at the end of a turn."""
        for sentence in self._speech.flush():
            await self.say(sentence)
        self._bus.publish(TtsEnd())

    @property
    def muted(self) -> bool:
        return self._muted

    async def toggle_mute(self) -> bool:
        """``Ctrl+M``. Muting also cuts whatever is playing."""
        self._muted = not self._muted
        if self._muted:
            await self._tts.stop()
            self._bus.publish(TtsEnd(interrupted=True))
        return self._muted

    # -- lifecycle ---------------------------------------------------------- #

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks = []
        await self._mic.stop()
        await self._stt.close()
        await self._tts.close()

    async def __aenter__(self) -> VoiceSession:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()


__all__ = ["AudioUnavailable", "SttError", "TtsError", "VoiceSession"]
