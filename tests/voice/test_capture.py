"""Microphone capture, without a microphone.

What is worth testing here is the thread bridge and its back-pressure policy, not
PortAudio. The callback is invoked directly from a worker thread, exactly as
PortAudio would.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from jarvis.voice.capture import AudioUnavailable, Microphone


def frame(byte: int = 1, samples: int = 320) -> bytes:
    return bytes([byte, 0]) * samples


async def test_frames_cross_the_thread_boundary_in_order() -> None:
    """The callback runs on PortAudio's thread; frames must arrive intact."""
    mic = Microphone()
    mic._loop = asyncio.get_running_loop()
    mic._stream = object()  # pretend the device is open

    done = threading.Event()

    def producer() -> None:
        for index in range(5):
            mic._on_frame(frame(index + 1), 320, None, None)
        done.set()

    threading.Thread(target=producer).start()
    await asyncio.to_thread(done.wait)

    received = []
    async for chunk in mic.frames():
        received.append(chunk)
        if len(received) == 5:
            await mic.stop()
            break

    assert received == [frame(i + 1) for i in range(5)]


async def test_a_full_queue_drops_instead_of_blocking() -> None:
    """A stalled consumer must never stall the real-time thread."""
    mic = Microphone(queue_frames=3)
    mic._loop = asyncio.get_running_loop()
    mic._stream = object()

    for _ in range(10):
        mic._on_frame(frame(), 320, None, None)
    await asyncio.sleep(0)  # let call_soon_threadsafe callbacks run

    assert mic.dropped == 7
    assert mic._queue.qsize() == 3
    await mic.stop()


async def test_frames_stops_when_the_stream_does() -> None:
    """Without this the UI would await a device that will never speak again."""
    mic = Microphone()
    mic._loop = asyncio.get_running_loop()
    mic._stream = object()
    mic._on_frame(frame(), 320, None, None)
    await asyncio.sleep(0)

    seen = []

    async def read() -> None:
        async for chunk in mic.frames():
            seen.append(chunk)

    reader = asyncio.create_task(read())
    await asyncio.sleep(0.05)
    await mic.stop()
    await asyncio.wait_for(reader, timeout=2)

    assert seen == [frame()]


async def test_missing_device_is_a_clear_error_not_a_crash() -> None:
    mic = Microphone(device="no-such-device-42")
    with pytest.raises(AudioUnavailable):
        await mic.start()


async def test_callback_after_stop_is_ignored() -> None:
    """Teardown races are normal: PortAudio may fire once more on the way out."""
    mic = Microphone()
    mic._loop = asyncio.get_running_loop()
    await mic.stop()
    mic._on_frame(frame(), 320, None, None)
    await asyncio.sleep(0)
    assert mic._queue.qsize() <= 1  # queued or dropped, but never raised
