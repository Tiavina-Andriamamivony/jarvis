"""Tier A adapter, driven against a fake agent speaking real ACP.

The fake mirrors the handshake captured from Gemini CLI and OpenCode, so these
tests exercise the protocol rather than a mock of the adapter's own assumptions.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from jarvis.core.events import (
    Event,
    PermissionRequest,
    ProviderError,
    ProviderOutput,
    ToolCall,
)
from jarvis.providers.acp import adapter
from jarvis.providers.acp.adapter import AcpProvider
from jarvis.providers.base import ProviderFailure, State
from jarvis.providers.registry import ACP_CAPS, DetectedProvider, ProviderSpec, Tier

AGENT = Path(__file__).parent / "fake_acp_agent.py"


def provider(mode: str = "normal", cwd: Path | None = None) -> AcpProvider:
    """Build an adapter wired to the fake agent in ``mode``."""
    spec = ProviderSpec(
        id="fake",
        name="Fake Agent",
        tier=Tier.ACP,
        executables=("python",),
        args=(str(AGENT), mode),
        capabilities=ACP_CAPS,
        notes="test double",
    )
    return AcpProvider(DetectedProvider(spec=spec, path=Path(sys.executable)), cwd=cwd)


async def collect(
    prov: AcpProvider,
    count: int,
    *,
    kind: type[Event] | tuple[type[Event], ...] = (ProviderOutput, ToolCall, PermissionRequest),
    timeout: float = 30,
) -> list[Event]:
    """Read until ``count`` events of ``kind`` have arrived.

    Counting only the interesting kinds matters: lifecycle events (STARTING,
    READY, CommandSent) reach the stream first and would otherwise consume the
    budget before any content appears.

    Returns every event seen, so assertions can still inspect lifecycle ones.
    """
    events: list[Event] = []
    matched = 0

    async def _read() -> None:
        nonlocal matched
        async for event in prov.stream():
            events.append(event)
            if isinstance(event, kind):
                matched += 1
                if matched >= count:
                    return

    await asyncio.wait_for(_read(), timeout=timeout)
    return events


def text_of(events: list[Event], channel: str = "assistant") -> str:
    return "".join(
        e.text for e in events if isinstance(e, ProviderOutput) and e.channel == channel
    )


async def test_handshake_reports_agent_identity() -> None:
    prov = provider()
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        assert prov.status() is State.READY
        assert prov.agent_info["name"] == "fake-agent"
        assert prov.agent_capabilities["loadSession"] is True
    finally:
        await prov.stop()


async def test_prompt_streams_chunks_in_order() -> None:
    prov = provider()
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("hello")
        events = await collect(prov, 4)
    finally:
        await prov.stop()

    assert text_of(events) == "Hello world"
    tools = [e for e in events if isinstance(e, ToolCall)]
    assert [t.status for t in tools] == ["pending", "completed"]


async def test_thoughts_are_separated_from_the_answer() -> None:
    prov = provider("thought")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("hi")
        events = await collect(prov, 5)
    finally:
        await prov.stop()

    assert text_of(events, "thought") == "thinking hard"
    assert text_of(events, "assistant") == "Hello world"


async def test_banner_lines_on_stdout_are_ignored() -> None:
    """Real agents print banners; a stray line must not break the handshake."""
    prov = provider("noise")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        assert prov.status() is State.READY
    finally:
        await prov.stop()


async def _permission_round_trip(option: str | None) -> list[Event]:
    """Run the permission mode, answering with ``option`` when asked."""
    prov = provider("permission")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("delete everything")

        events: list[Event] = []
        answered = False

        async def _read() -> None:
            nonlocal answered
            async for event in prov.stream():
                events.append(event)
                if isinstance(event, PermissionRequest) and not answered:
                    answered = True
                    assert await prov.answer_permission(event.request_id, option)
                # The agent echoes the outcome as prose once we have answered.
                elif answered and isinstance(event, ProviderOutput) and "outcome" in event.text:
                    return

        await asyncio.wait_for(_read(), timeout=30)
        return events
    finally:
        await prov.stop()


async def test_a_permission_request_is_surfaced_before_anything_is_answered() -> None:
    """ADR-0007: the request reaches the human; Jarvis never decides."""
    events = await _permission_round_trip("Reject")

    asked = [e for e in events if isinstance(e, PermissionRequest)]
    assert len(asked) == 1
    assert "rm -rf" in asked[0].description
    assert asked[0].options == ("Allow", "Reject")
    # The tripwire fired, so the panel will demand the distinct word.
    assert asked[0].destructive is True


async def test_the_chosen_option_reaches_the_agent() -> None:
    """The net gain of tier A: a structured decision point, actually answered."""
    events = await _permission_round_trip("Allow")
    outcome = text_of(events)
    assert "selected" in outcome
    assert "allow" in outcome.lower()


async def test_declining_sends_cancelled_not_a_selection() -> None:
    events = await _permission_round_trip(None)
    assert "cancelled" in text_of(events)
    assert "selected" not in text_of(events)


async def test_an_unknown_option_declines_rather_than_guessing() -> None:
    """Answering with a label the agent never offered would be inventing consent."""
    events = await _permission_round_trip("Delete everything twice")
    assert "cancelled" in text_of(events)


async def test_an_unanswered_request_expires_into_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Walking away must decline, never approve: silence is not consent."""
    monkeypatch.setattr(adapter, "PERMISSION_TIMEOUT_S", 0.2)
    prov = provider("permission")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("delete everything")
        events = await collect(prov, 3, timeout=30)
    finally:
        await prov.stop()

    assert "timed out" in text_of(events, "log")
    # The agent echoes what we answered, so this is the refusal as it saw it.
    outcome = text_of(events)
    assert "cancelled" in outcome
    assert "selected" not in outcome


async def test_a_late_answer_is_reported_as_not_delivered() -> None:
    prov = provider("permission")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        assert await prov.answer_permission("9001", "Allow") is False
    finally:
        await prov.stop()


async def test_file_read_callback_is_served(tmp_path: Path) -> None:
    (tmp_path / "target.txt").write_text("file contents", encoding="utf-8")
    prov = provider("readfile", cwd=tmp_path)
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("read it")
        events = await collect(prov, 1)
    finally:
        await prov.stop()

    assert "file contents" in text_of(events)


async def test_path_traversal_is_refused(tmp_path: Path) -> None:
    """Jarvis must not become the easier path to a file outside the session."""
    prov = provider("readfile", cwd=tmp_path)
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        # The fake asks for "target.txt"; make the resolved path escape.
        with pytest.raises(ValueError, match="escapes"):
            prov._safe_path("../../etc/passwd")
        assert prov._safe_path("inside.txt").parent == tmp_path.resolve()
    finally:
        await prov.stop()


async def test_turn_error_is_reported_and_session_survives() -> None:
    prov = provider("error")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("boom")
        events = await collect(prov, 1, kind=ProviderError)
        errors = [e for e in events if isinstance(e, ProviderError)]
        assert errors and "model unavailable" in errors[0].message
        # A failed turn must leave the session usable, not wedged in WORKING.
        await asyncio.wait_for(_until(lambda: prov.status() is State.READY), timeout=10)
    finally:
        await prov.stop()


async def test_unsupported_protocol_version_fails_clearly() -> None:
    prov = provider("bad_version")
    with pytest.raises(ProviderFailure, match="protocolVersion"):
        await asyncio.wait_for(prov.start(), timeout=30)
    assert prov.status() is State.ERROR


async def test_missing_session_id_fails_clearly() -> None:
    prov = provider("no_session")
    with pytest.raises(ProviderFailure, match="sessionId"):
        await asyncio.wait_for(prov.start(), timeout=30)


async def test_crash_at_startup_includes_stderr() -> None:
    prov = provider("crash")
    with pytest.raises(ProviderFailure) as info:
        await asyncio.wait_for(prov.start(), timeout=30)
    assert "fatal startup error" in str(info.value)


async def test_missing_binary_fails_without_hanging() -> None:
    spec = ProviderSpec(
        id="ghost",
        name="Ghost",
        tier=Tier.ACP,
        executables=("ghost",),
        args=(),
        capabilities=ACP_CAPS,
        notes="missing",
    )
    prov = AcpProvider(DetectedProvider(spec=spec, path=Path("/definitely/not/here")))
    with pytest.raises(ProviderFailure):
        await asyncio.wait_for(prov.start(), timeout=20)


async def test_send_prompt_before_start_is_rejected() -> None:
    with pytest.raises(ProviderFailure, match="not started"):
        await provider().send_prompt("too early")


async def test_stop_is_idempotent() -> None:
    prov = provider()
    await asyncio.wait_for(prov.start(), timeout=30)
    await prov.stop()
    await asyncio.wait_for(prov.stop(), timeout=10)
    assert prov.status() is State.STOPPED


async def test_stream_ends_when_the_agent_exits() -> None:
    """stream() must terminate, or the UI would wait on a dead provider."""
    prov = provider()
    await asyncio.wait_for(prov.start(), timeout=30)
    await prov.stop()

    async def drain() -> int:
        return len([e async for e in prov.stream()])

    await asyncio.wait_for(drain(), timeout=10)


async def test_cancel_keeps_the_session_alive() -> None:
    """ACP has a first-class cancel, so no signals and no session loss."""
    prov = provider()
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.cancel()
        events = await collect(prov, 1, kind=ProviderOutput)
        assert "[cancelled]" in text_of(events)
        assert prov.status() is not State.ERROR
    finally:
        await prov.stop()


async def _until(predicate: object) -> None:
    while not predicate():  # type: ignore[operator]
        await asyncio.sleep(0.01)
