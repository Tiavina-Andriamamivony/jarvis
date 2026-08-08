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
    TtsEnd,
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
    """Frames on demand, optionally pausing partway.

    The gate exists because the frames are otherwise delivered in one burst: a
    test that wants to observe the state *during* an utterance has to be able to
    stop the tape there, rather than racing a `sleep` against the whole list.
    """

    def __init__(self, frames: list[bytes], *, gate_after: int | None = None) -> None:
        self._frames = frames
        self._gate_after = gate_after
        self.resume = asyncio.Event()

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def frames(self) -> AsyncIterator[bytes]:
        for index, frame in enumerate(self._frames):
            if index == self._gate_after:
                await self.resume.wait()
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
        # Playback is instant here unless a test says otherwise, so `speaking`
        # is settable rather than derived from a task that never runs.
        self.speaking = False

    async def speak(self, text: str) -> None:
        self.spoken.append(text)

    def prewarm(self) -> None: ...

    async def stop(self) -> None:
        self.stops += 1
        self.speaking = False

    async def close(self) -> None: ...


async def session(
    frames: list[bytes],
    *,
    duck: bool = False,
    duck_max_ms: int = 10_000,
    retry_after_ms: int = 5_000,
    gate_after: int | None = None,
    pause_while_speaking: bool = True,
    tts_speaking: bool = False,
) -> tuple[VoiceSession, FakeStt, FakeTts, list[Event]]:
    bus = EventBus()
    seen: list[Event] = []

    async def record(event: Event) -> None:
        seen.append(event)

    bus.subscribe(handler=record, name="recorder")
    await bus.start()

    config = Config.model_validate(
        {
            "vad": {"silence_ms": 200, "min_speech_ms": 60},
            "tts": {
                "duck_while_listening": duck,
                "duck_max_ms": duck_max_ms,
                "retry_after_ms": retry_after_ms,
            },
            "stt": {"pause_while_speaking": pause_while_speaking},
        }
    )
    voice = VoiceSession(config, bus)
    stt, tts = FakeStt(), FakeTts()
    tts.speaking = tts_speaking
    voice._mic = FakeMic(frames, gate_after=gate_after)  # type: ignore[assignment]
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


async def test_a_transient_failure_retries_after_the_cooldown() -> None:
    """A network blip must not silence the rest of the session."""
    voice, _, tts, _ = await session([], retry_after_ms=200)
    tts.failure = "websocket: connection reset by peer"

    await voice.say("first")
    assert tts.spoken == ["first"]
    await asyncio.sleep(0.05)  # the bus delivers on its own tasks
    assert voice.muted is True

    # Still inside the cooldown: skipped without touching the socket.
    await voice.say("second")
    assert tts.spoken == ["first"]

    # Past the cooldown the next sentence retries, and success unmutes.
    await asyncio.sleep(0.3)
    tts.failure = None
    await voice.say("third")
    assert tts.spoken == ["first", "third"]
    assert voice.muted is False


async def test_a_transient_failure_remutes_without_repeating_the_notice() -> None:
    """A retry that fails again keeps the voice down, reported once."""
    voice, _, tts, seen = await session([], retry_after_ms=200)
    tts.failure = "websocket: connection reset by peer"

    await voice.say("first")
    await asyncio.sleep(0.3)  # the cooldown is served
    await voice.say("second")  # retries, and fails again
    await asyncio.sleep(0.05)  # the bus delivers on its own tasks

    assert voice.muted is True
    assert tts.spoken == ["first", "second"]
    notices = [e for e in kinds(seen, ProviderOutput) if "voice off" in e.text]
    assert len(notices) == 1
    assert "retrying" in notices[0].text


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


# -- TTS ducking (ADR-0007) -------------------------------------------------- #


async def test_ducking_holds_a_sentence_while_the_microphone_hears_speech() -> None:
    """On speakers, speaking into an open mic is how Jarvis transcribes itself."""
    voice, _, tts, _ = await session([tone()] * 30, duck=True)
    async with voice:
        await asyncio.sleep(0.05)  # let the VAD reach SPEECH
        await voice.say("this should wait")
        assert tts.spoken == []
        assert voice.held == ["this should wait"]


async def test_what_was_held_is_spoken_once_the_room_goes_quiet() -> None:
    """Held, not dropped: an answer with sentences missing is worse than a late one."""
    voice, _, tts, seen = await session(
        [tone()] * 10 + [quiet()] * 20, duck=True, gate_after=10
    )
    async with voice:
        await asyncio.sleep(0.05)  # the tape is paused mid-utterance
        await voice.say("first")
        await voice.say("second")
        assert tts.spoken == []

        voice._mic.resume.set()  # type: ignore[attr-defined]
        await asyncio.sleep(0.3)  # the VAD commits on the trailing silence
        assert tts.spoken == ["first", "second"]
        # The turn is only audibly over once the held text has been said.
        assert kinds(seen, TtsEnd)


async def test_ducking_is_opt_out() -> None:
    """Headphones are the documented setup; the delay should not be forced."""
    voice, _, tts, _ = await session([tone()] * 30, duck=False)
    async with voice:
        await asyncio.sleep(0.05)
        await voice.say("straight through")
        assert tts.spoken == ["straight through"]


async def test_a_disarmed_microphone_does_not_duck() -> None:
    """Nothing is being uploaded, so there is no loop to break."""
    voice, _, tts, _ = await session([tone()] * 30, duck=True)
    async with voice:
        await asyncio.sleep(0.05)
        await voice.toggle_armed()
        await voice.say("no reason to wait")
        assert tts.spoken == ["no reason to wait"]


async def test_disarming_releases_whatever_was_already_held() -> None:
    """Otherwise it waits for a microphone that is not coming back."""
    voice, _, tts, _ = await session([tone()] * 30, duck=True)
    async with voice:
        await asyncio.sleep(0.05)
        await voice.say("held")
        assert tts.spoken == []

        await voice.toggle_armed()
        assert tts.spoken == ["held"]


async def test_muting_beats_ducking() -> None:
    """Muted means silent, not queued for later."""
    voice, _, tts, _ = await session([tone()] * 30, duck=True)
    async with voice:
        await voice.toggle_mute()
        await asyncio.sleep(0.05)
        await voice.say("never")
        assert (tts.spoken, voice.held) == ([], [])


async def test_held_text_is_spoken_even_if_the_microphone_never_goes_quiet() -> None:
    """A room that never falls silent must not swallow the answer whole."""
    voice, _, tts, _ = await session([tone()] * 50, duck=True, duck_max_ms=100)
    async with voice:
        await asyncio.sleep(0.05)  # let the VAD reach SPEECH and stay there
        await voice.say("stuck")
        assert tts.spoken == []
        await asyncio.sleep(0.8)  # past the watchdog interval and the grace
        assert tts.spoken == ["stuck"]


async def test_duck_max_zero_restores_wait_forever() -> None:
    """The watchdog is opt-in: a user may prefer silence over a loud answer."""
    voice, _, tts, _ = await session([tone()] * 50, duck=True, duck_max_ms=0)
    async with voice:
        await asyncio.sleep(0.05)
        await voice.say("never")
        await asyncio.sleep(0.8)
        assert tts.spoken == []
        assert voice.held == ["never"]


async def test_after_a_forced_release_a_new_sentence_is_held_again() -> None:
    """Releasing the backlog must not turn into speaking over an open mic.

    The watchdog spoke the first sentence into a mic that is still loud; the
    next one waits its own grace period rather than joining in.
    """
    voice, _, tts, _ = await session([tone()] * 50, duck=True, duck_max_ms=100)
    async with voice:
        await asyncio.sleep(0.05)
        await voice.say("first")
        await asyncio.sleep(0.8)  # the watchdog releases the first
        assert tts.spoken == ["first"]
        await voice.say("second")
        assert tts.spoken == ["first"]  # held, not spoken over the noise
        assert voice.held == ["second"]


# -- pausing capture while the agent speaks ---------------------------------- #


async def test_nothing_is_uploaded_while_the_agent_is_speaking() -> None:
    """On speakers the mic hears the answer, and transcribing it costs tokens."""
    voice, stt, tts, _ = await session([tone()] * 30)
    async with voice:
        tts.speaking = True
        await asyncio.sleep(0.2)

    assert stt.sent == []
    assert stt.commits == 0


async def test_capture_resumes_once_playback_ends() -> None:
    """A microphone that never reopens is worse than one that hears itself."""
    voice, stt, tts, _ = await session([tone()] * 30, gate_after=10, tts_speaking=True)
    async with voice:
        await asyncio.sleep(0.05)
        assert stt.sent == []

        tts.speaking = False
        voice._mic.resume.set()  # type: ignore[attr-defined]
        await asyncio.sleep(0.2)

    assert stt.sent != []


async def test_pausing_can_be_switched_off_for_a_headset() -> None:
    """Nothing loops back on headphones, and barge-in is worth more there."""
    voice, stt, tts, _ = await session([tone()] * 30, pause_while_speaking=False)
    async with voice:
        tts.speaking = True
        await asyncio.sleep(0.2)

    assert stt.sent != []


async def test_the_vu_meter_still_moves_while_paused() -> None:
    """It has to read as a mute, not as a dead microphone."""
    voice, _, tts, seen = await session([tone()] * 20)
    async with voice:
        tts.speaking = True
        await asyncio.sleep(0.2)

    assert len(kinds(seen, AudioLevel)) == 20


async def test_playback_starting_mid_sentence_does_not_strand_the_vad() -> None:
    """A machine left in SPEECH would glue this sentence onto the next one."""
    voice, stt, tts, _ = await session([tone()] * 30, gate_after=10)
    async with voice:
        await asyncio.sleep(0.05)  # the VAD is now in SPEECH
        assert voice._vad.state.value != "silence"

        tts.speaking = True
        voice._mic.resume.set()  # type: ignore[attr-defined]
        await asyncio.sleep(0.2)

        # What was already captured is committed rather than left hanging.
        assert stt.commits == 1
        assert voice._vad.state.value == "silence"
