"""The voice loop, with fake audio and fake transcription.

What matters here is the wiring: silence must not reach the network, a commit
must produce a final VoiceText, and speech must cut playback. All of it is
observable on the event bus, which is the point of routing everything through it.
"""

from __future__ import annotations

import asyncio
import math
import struct
from collections.abc import AsyncIterator
from typing import Any

from jarvis.core.config import Config
from jarvis.core.events import (
    AudioLevel,
    Event,
    EventBus,
    ProviderOutput,
    VoiceStart,
    VoiceStop,
    VoiceText,
)
from jarvis.voice.session import VoiceSession
from jarvis.voice.stt import Transcript
from jarvis.voice.vad import EnergyVad

SAMPLES = 320  # 20 ms at 16 kHz


def tone() -> bytes:
    peak = int(0.4 * 32767)
    return struct.pack(
        f"<{SAMPLES}h",
        *(int(peak * math.sin(2 * math.pi * 440 * n / 16_000)) for n in range(SAMPLES)),
    )


def quiet() -> bytes:
    return b"\x00\x00" * SAMPLES


class FakeMic:
    def __init__(self, frames: list[bytes]) -> None:
        self._frames = frames

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def frames(self) -> AsyncIterator[bytes]:
        for frame in self._frames:
            yield frame
            await asyncio.sleep(0)


class FakeStt:
    """Records what crossed the network and answers commits with a transcript."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.commits = 0
        self._queue: asyncio.Queue[Transcript | None] = asyncio.Queue()

    async def connect(self) -> None: ...

    async def send_audio(self, frame: bytes, *, commit: bool = False) -> None:
        self.sent.append(frame)

    async def commit(self) -> None:
        self.commits += 1
        self._queue.put_nowait(Transcript(text="crée un endpoint", final=True))

    async def transcripts(self) -> AsyncIterator[Transcript]:
        while True:
            item = await self._queue.get()
            if item is None:
                return
            yield item

    async def close(self) -> None:
        self._queue.put_nowait(None)


class FakeTts:
    def __init__(self, failure: str | None = None) -> None:
        self.spoken: list[str] = []
        self.stops = 0
        # Mirrors ElevenTts: a refusal surfaces inside the synthesis task, so it
        # is read afterwards rather than raised.
        self.failure = failure

    async def speak(self, text: str) -> None:
        self.spoken.append(text)

    async def stop(self) -> None:
        self.stops += 1

    async def close(self) -> None: ...


async def session(frames: list[bytes]) -> tuple[VoiceSession, FakeStt, FakeTts, list[Event]]:
    bus = EventBus()
    seen: list[Event] = []

    async def record(event: Event) -> None:
        seen.append(event)

    bus.subscribe(handler=record, name="recorder")
    await bus.start()

    config = Config.model_validate({"vad": {"silence_ms": 200, "min_speech_ms": 60}})
    voice = VoiceSession(config, bus)
    stt, tts = FakeStt(), FakeTts()
    voice._mic = FakeMic(frames)  # type: ignore[assignment]
    voice._stt = stt  # type: ignore[assignment]
    voice._tts = tts  # type: ignore[assignment]
    voice._vad._strategy = EnergyVad(threshold=0.02)
    return voice, stt, tts, seen


def kinds(events: list[Event], kind: type[Event]) -> list[Any]:
    return [e for e in events if isinstance(e, kind)]


async def test_silence_never_reaches_the_network() -> None:
    """A microphone left open must not upload the room all day (ADR-0003)."""
    voice, stt, _, seen = await session([quiet()] * 20)
    async with voice:
        await asyncio.sleep(0.1)

    assert stt.sent == []
    assert stt.commits == 0
    # The vu-meter still gets every frame: it is local.
    assert len(kinds(seen, AudioLevel)) == 20


async def test_an_utterance_commits_and_produces_a_final_transcript() -> None:
    """The silence, not a key press, is what sends the prompt."""
    voice, stt, _, seen = await session([tone()] * 10 + [quiet()] * 15)
    async with voice:
        await asyncio.sleep(0.2)

    assert kinds(seen, VoiceStart)
    assert kinds(seen, VoiceStop)
    assert stt.commits == 1
    finals = [e for e in kinds(seen, VoiceText) if e.is_final]
    assert [e.text for e in finals] == ["crée un endpoint"]


async def test_only_speech_frames_are_uploaded() -> None:
    voice, stt, _, _ = await session([quiet()] * 5 + [tone()] * 10 + [quiet()] * 15)
    async with voice:
        await asyncio.sleep(0.2)

    # The leading silence never went out. The trailing frames do, because the
    # sentence is not over until the VAD says so -- so what is uploaded is the
    # utterance plus its trailing window, never the five quiet frames before it.
    assert 10 <= len(stt.sent) <= 25
    assert stt.sent.count(quiet()) <= 15


async def test_speaking_cuts_the_voice_playback() -> None:
    """Barge-in: the user talking outranks whatever Jarvis is saying."""
    voice, _, tts, _ = await session([tone()] * 10 + [quiet()] * 15)
    async with voice:
        await asyncio.sleep(0.2)

    assert tts.stops >= 1


async def test_agent_text_is_spoken_sentence_by_sentence() -> None:
    voice, _, tts, _ = await session([])
    await voice.feed_agent_text("I read the file. ")
    await voice.feed_agent_text("Now editing")
    await voice.flush_agent_text()

    assert tts.spoken == ["I read the file.", "Now editing"]


async def test_a_refused_voice_mutes_once_and_says_so() -> None:
    """A subscription error repeated per sentence would bury the answer."""
    voice, _, tts, seen = await session([])
    tts.failure = "Free users cannot use library voices via the API."

    await voice.say("first")
    await voice.say("second")
    await voice.say("third")
    await asyncio.sleep(0.05)  # the bus delivers on its own tasks

    notices = [e for e in kinds(seen, ProviderOutput) if "voice off" in e.text]
    assert len(notices) == 1
    assert "Free users cannot" in notices[0].text
    assert voice.muted is True
    # Only the first sentence was ever attempted.
    assert tts.spoken == ["first"]


async def test_mute_silences_output_and_cuts_playback() -> None:
    """Ctrl+M must stop the current sentence, not just the next one."""
    voice, _, tts, _ = await session([])
    assert await voice.toggle_mute() is True
    assert tts.stops == 1

    await voice.say("you should not hear this")
    assert tts.spoken == []

    assert await voice.toggle_mute() is False
    await voice.say("but this yes")
    assert tts.spoken == ["but this yes"]


async def test_disarming_stops_uploading_but_keeps_the_session() -> None:
    """Ctrl+S must not cost a reconnection: silence the room, keep the socket."""
    voice, stt, _, seen = await session([tone()] * 30)
    async with voice:
        await asyncio.sleep(0.02)
        assert await voice.toggle_armed() is False
        sent_at_cut = len(stt.sent)
        await asyncio.sleep(0.2)

    # Nothing new crossed the network after the cut, yet the vu-meter kept
    # moving -- a visible mute rather than a dead microphone.
    assert len(stt.sent) == sent_at_cut
    assert len(kinds(seen, AudioLevel)) == 30


async def test_disarming_mid_sentence_commits_what_was_captured() -> None:
    """Leaving the VAD in SPEECH would prepend those words to the next one."""
    voice, stt, _, _ = await session([tone()] * 30)
    async with voice:
        await asyncio.sleep(0.05)  # speech is under way
        await voice.toggle_armed()

    assert stt.commits == 1
