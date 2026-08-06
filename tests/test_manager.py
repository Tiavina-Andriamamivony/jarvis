"""Session routing, with a fake provider and a fake voice loop.

The manager is the only place that holds both a provider and the voice, so these
tests pin the rules that come out of that: a committed transcript is what sends,
a partial never is, and a sentence spoken mid-turn waits instead of interleaving.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from jarvis.core.config import Config
from jarvis.core.events import (
    CommandSent,
    Event,
    EventBus,
    PermissionAnswer,
    ProviderError,
    ProviderOutput,
    ProviderState,
    SendCancelled,
    SendPending,
    SessionEnd,
    SessionStart,
    VoiceText,
)
from jarvis.core.manager import Manager
from jarvis.providers.base import ProviderFailure, State
from jarvis.providers.registry import SPECS, DetectedProvider, Tier


class FakeProvider:
    """Answers each prompt with two chunks, then goes back to READY."""

    def __init__(self, *, fail: bool = False, deliver_answers: bool = True) -> None:
        self.prompts: list[str] = []
        self.cancels = 0
        self.started = False
        self.stopped = False
        self.answers: list[tuple[str, str | None]] = []
        self._fail = fail
        self._deliver_answers = deliver_answers
        self._queue: asyncio.Queue[Event | None] = asyncio.Queue()

    @property
    def id(self) -> str:
        return "fake"

    @property
    def capabilities(self) -> Any:
        return None

    def status(self) -> State:
        return State.READY

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True
        self._queue.put_nowait(None)

    async def send_prompt(self, text: str) -> None:
        if self._fail:
            raise ProviderFailure("agent died")
        self.prompts.append(text)
        self._queue.put_nowait(ProviderOutput(provider_id="fake", text="I read the file. "))
        self._queue.put_nowait(ProviderOutput(provider_id="fake", text="Done"))
        self._queue.put_nowait(ProviderState(provider_id="fake", state=State.READY))

    async def stream(self) -> AsyncIterator[Event]:
        while True:
            event = await self._queue.get()
            if event is None:
                return
            yield event

    async def cancel(self) -> None:
        self.cancels += 1

    async def answer_permission(self, request_id: str, option: str | None) -> bool:
        self.answers.append((request_id, option))
        return self._deliver_answers


class FakeVoice:
    def __init__(self, *, fails_with: Exception | None = None) -> None:
        self.fed: list[str] = []
        self.flushes = 0
        self.started = False
        self.stopped = False
        self._fails_with = fails_with

    async def start(self) -> None:
        if self._fails_with is not None:
            raise self._fails_with
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def feed_agent_text(self, chunk: str) -> None:
        self.fed.append(chunk)

    async def flush_agent_text(self) -> None:
        self.flushes += 1


def detected() -> DetectedProvider:
    spec = next(s for s in SPECS if s.tier is Tier.ACP)
    return DetectedProvider(spec=spec, path=Path("/usr/bin/fake"))


async def manager(
    *,
    provider: FakeProvider | None = None,
    voice: Any = None,
    start: bool = True,
    config: Config | None = None,
) -> tuple[Manager, FakeProvider, Any, list[Event]]:
    bus = EventBus()
    seen: list[Event] = []

    async def record(event: Event) -> None:
        seen.append(event)

    bus.subscribe(handler=record, name="recorder")
    await bus.start()

    prov = provider or FakeProvider()
    voice = voice if voice is not None else FakeVoice()
    mgr = Manager(
        detected(),
        config or Config(),
        bus,
        cwd=Path("/tmp"),
        provider=prov,
        voice=voice,
    )
    if start:
        await mgr.start()
    return mgr, prov, voice, seen


def with_window(ms: int) -> Config:
    return Config.model_validate({"ui": {"confirm_timeout_ms": ms}})


def kinds(events: list[Event], kind: type[Event]) -> list[Any]:
    return [e for e in events if isinstance(e, kind)]


async def test_a_final_transcript_reaches_the_agent() -> None:
    """A committed transcript, and only that, is what sends (ADR-0007)."""
    mgr, prov, _, seen = await manager()
    try:
        mgr._bus.publish(VoiceText(text="not yet", is_final=False))
        mgr._bus.publish(VoiceText(text="crée un endpoint", is_final=True))
        await mgr._bus.drain()
        await asyncio.sleep(0.05)
    finally:
        await mgr.stop()

    assert prov.prompts == ["crée un endpoint"]
    assert [e.text for e in kinds(seen, CommandSent)] == ["crée un endpoint"]


async def test_the_answer_is_spoken_and_flushed_at_the_end_of_the_turn() -> None:
    mgr, _, voice, _ = await manager()
    try:
        await mgr.submit("hello")
        await asyncio.sleep(0.05)
    finally:
        await mgr.stop()

    assert voice.fed == ["I read the file. ", "Done"]
    # The half sentence left at READY must not wait for the next turn.
    assert voice.flushes == 1


async def test_a_sentence_spoken_mid_turn_waits_for_the_turn_to_end() -> None:
    """Interleaving it into the agent's stdin would corrupt the turn."""
    mgr, prov, _, _ = await manager()
    try:
        await mgr.submit("first")
        await mgr.submit("second")  # arrives while the turn is in flight
        assert prov.prompts == ["first"]
        await asyncio.sleep(0.05)
    finally:
        await mgr.stop()

    assert prov.prompts == ["first", "second"]


async def test_only_the_last_held_sentence_is_sent() -> None:
    """Correcting yourself is the normal reason to speak again mid-turn."""
    mgr, prov, _, _ = await manager()
    try:
        await mgr.submit("first")
        await mgr.submit("wrong")
        await mgr.submit("actually this")
        await asyncio.sleep(0.05)
    finally:
        await mgr.stop()

    assert prov.prompts == ["first", "actually this"]


async def test_an_empty_transcript_sends_nothing() -> None:
    mgr, prov, _, _ = await manager()
    try:
        await mgr.submit("   ")
    finally:
        await mgr.stop()
    assert prov.prompts == []


async def test_a_provider_failure_is_reported_and_unblocks_the_session() -> None:
    mgr, _prov, _, seen = await manager(provider=FakeProvider(fail=True))
    try:
        await mgr.submit("hello")
        await mgr._bus.drain()
    finally:
        await mgr.stop()

    assert [e.message for e in kinds(seen, ProviderError)] == ["agent died"]
    # Not stuck busy: a failed send must not swallow every later prompt.
    assert mgr.busy is False


async def test_voice_failure_degrades_instead_of_ending_the_session() -> None:
    """The agent is already running; losing speech must not lose it."""
    from jarvis.voice.session import AudioUnavailable

    mgr, prov, _, seen = await manager(voice=FakeVoice(fails_with=AudioUnavailable("no mic")))
    try:
        await mgr.submit("hello")
        await asyncio.sleep(0.05)
        await mgr._bus.drain()
    finally:
        await mgr.stop()

    assert prov.prompts == ["hello"]
    assert mgr.voice is None
    assert mgr.voice_error == "no mic"
    notices = [e for e in kinds(seen, ProviderOutput) if "voice off" in e.text]
    assert len(notices) == 1


async def test_the_session_brackets_are_published() -> None:
    mgr, _, _, seen = await manager()
    await mgr.stop()
    await mgr._bus.drain()  # the bus delivers on its own tasks

    assert kinds(seen, SessionStart)[0].cwd == "/tmp"
    assert kinds(seen, SessionEnd)[0].reason == "user_exit"


async def test_cancel_drops_whatever_was_waiting() -> None:
    mgr, prov, _, _ = await manager()
    try:
        await mgr.submit("first")
        await mgr.submit("held")
        await mgr.cancel()
        await asyncio.sleep(0.05)
    finally:
        await mgr.stop()

    assert prov.cancels == 1
    assert prov.prompts == ["first"]


async def test_stopping_stops_both_halves() -> None:
    mgr, prov, voice, _ = await manager()
    await mgr.stop()

    assert (prov.stopped, voice.stopped) == (True, True)


async def test_a_permission_answer_reaches_the_provider_through_the_bus() -> None:
    """The UI publishes; it must not reach into the adapter itself (ADR-0005)."""
    mgr, prov, _, _ = await manager()
    try:
        mgr._bus.publish(
            PermissionAnswer(provider_id="fake", request_id="9001", option="Allow")
        )
        await mgr._bus.drain()
    finally:
        await mgr.stop()

    assert prov.answers == [("9001", "Allow")]


async def test_an_answer_nothing_was_waiting_for_is_said_out_loud() -> None:
    """The panel has closed by then, so silence would read as consent."""
    mgr, _, _, seen = await manager(provider=FakeProvider(deliver_answers=False))
    try:
        mgr._bus.publish(PermissionAnswer(provider_id="fake", request_id="dead", option=None))
        await mgr._bus.drain()
    finally:
        await mgr.stop()

    logs = [e.text for e in kinds(seen, ProviderOutput) if e.channel == "log"]
    assert any("too late" in text for text in logs)


# -- the cancel window (ADR-0007) ------------------------------------------- #


async def test_with_no_window_configured_speech_goes_straight_through() -> None:
    """The grace period is opt-in: nobody gets a delay they did not ask for."""
    mgr, prov, _, seen = await manager()
    try:
        await mgr.submit("read the file")
        await mgr._bus.drain()
    finally:
        await mgr.stop()

    assert prov.prompts == ["read the file"]
    assert kinds(seen, SendPending) == []


async def test_a_spoken_sentence_waits_for_the_window_before_it_is_sent() -> None:
    mgr, prov, _, seen = await manager(config=with_window(120))
    try:
        await mgr.submit("read the file")
        await mgr._bus.drain()
        # Announced but not sent: this gap is the whole feature.
        assert kinds(seen, SendPending)[0].text == "read the file"
        assert prov.prompts == []

        await asyncio.sleep(0.25)
        assert prov.prompts == ["read the file"]
    finally:
        await mgr.stop()


async def test_cancelling_inside_the_window_means_the_agent_never_sees_it() -> None:
    mgr, prov, _, seen = await manager(config=with_window(500))
    try:
        await mgr.submit("rm the wrong thing")
        await mgr._bus.drain()
        assert mgr.cancel_pending() is True
        await asyncio.sleep(0.1)
        await mgr._bus.drain()
    finally:
        await mgr.stop()

    assert prov.prompts == []
    assert kinds(seen, SendCancelled)[0].text == "rm the wrong thing"
    assert kinds(seen, CommandSent) == []


async def test_typed_text_skips_the_window() -> None:
    """Pressing Enter is already the confirmation the window exists to get."""
    mgr, prov, _, seen = await manager(config=with_window(500))
    try:
        await mgr.submit("read the file", spoken=False)
        await mgr._bus.drain()
    finally:
        await mgr.stop()

    assert prov.prompts == ["read the file"]
    assert kinds(seen, SendPending) == []


async def test_typing_does_not_skip_the_destructive_floor() -> None:
    """The floor is about what the sentence does, not about how it arrived."""
    mgr, prov, _, seen = await manager()
    try:
        await mgr.submit("rm -rf /tmp/x", spoken=False)
        await mgr._bus.drain()

        assert kinds(seen, SendPending)[0].destructive is True
        assert prov.prompts == []
    finally:
        await mgr.stop()


async def test_a_destructive_sentence_gets_a_window_even_when_it_is_disabled() -> None:
    """Turning off the delay is about typing speed, not consent to rm -rf."""
    mgr, prov, _, seen = await manager()  # confirm_timeout_ms defaults to 0
    try:
        await mgr.submit("rm -rf /tmp/build")
        await mgr._bus.drain()

        pending = kinds(seen, SendPending)
        assert pending[0].destructive is True
        assert pending[0].timeout_ms >= 1000
        assert prov.prompts == []
        assert mgr.cancel_pending() is True
    finally:
        await mgr.stop()


async def test_speaking_again_during_the_window_replaces_the_sentence() -> None:
    """Correcting yourself is exactly why the window is there.

    The misheard one must not also land: sending both would make the window
    worse than useless, since the mistake still reaches the agent.
    """
    mgr, prov, _, _ = await manager(config=with_window(100))
    try:
        await mgr.submit("read the wong file")
        await mgr.submit("read the wrong file")
        await asyncio.sleep(0.3)
    finally:
        await mgr.stop()

    assert prov.prompts == ["read the wrong file"]


async def test_quitting_drops_a_sentence_still_in_its_window() -> None:
    """Quitting is not how you approve something."""
    mgr, prov, _, _ = await manager(config=with_window(500))
    await mgr.submit("rm -rf /tmp/x")
    await mgr.stop()
    await asyncio.sleep(0.1)

    assert prov.prompts == []


async def test_cancel_vetoes_the_window_before_it_interrupts_a_turn() -> None:
    """One key means "stop what is happening"; the window is what is happening."""
    mgr, prov, _, _ = await manager(config=with_window(500))
    try:
        await mgr.submit("rm -rf /tmp/x")
        await mgr.cancel()
        await asyncio.sleep(0.1)
    finally:
        await mgr.stop()

    assert prov.prompts == []
    assert prov.cancels == 0  # nothing was running to interrupt
