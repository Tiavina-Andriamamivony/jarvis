"""Tier B adapters: Claude Code and Codex CLI.

Both are driven against fakes emitting the event shapes captured from the real
binaries, so the tests pin the translation rather than the adapter's own guesses.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from jarvis.core.events import (
    CommandSent,
    Event,
    ProviderError,
    ProviderOutput,
    ToolCall,
)
from jarvis.providers.base import ProviderFailure, State
from jarvis.providers.jsonl.claude import ClaudeProvider
from jarvis.providers.jsonl.codex import CodexProvider
from jarvis.providers.registry import Capabilities, DetectedProvider, ProviderSpec, Tier

AGENT = Path(__file__).parent / "fake_jsonl_agent.py"


def build(cls: type, mode: str, variant: str = "normal", cwd: Path | None = None):  # type: ignore[no-untyped-def]
    spec = ProviderSpec(
        id="claude" if mode == "claude" else "codex",
        name=f"Fake {mode}",
        tier=Tier.JSONL,
        executables=("python",),
        args=(str(AGENT), mode, variant),
        capabilities=Capabilities(token_streaming=True),
        notes="test double",
    )
    return cls(DetectedProvider(spec=spec, path=Path(sys.executable)), cwd=cwd)


async def collect(
    prov: object,
    count: int,
    *,
    kind: type[Event] | tuple[type[Event], ...] = (ProviderOutput, ToolCall),
    timeout: float = 30,
) -> list[Event]:
    events: list[Event] = []
    matched = 0

    async def _read() -> None:
        nonlocal matched
        async for event in prov.stream():  # type: ignore[attr-defined]
            events.append(event)
            if isinstance(event, kind):
                matched += 1
                if matched >= count:
                    return

    await asyncio.wait_for(_read(), timeout=timeout)
    return events


async def until_text(prov: object, needle: str, *, timeout: float = 30) -> list[Event]:
    """Read until the assembled assistant text contains ``needle``.

    Counting events is fragile here: log lines and lifecycle events interleave
    with content, so a fixed count stops mid-word.
    """
    events: list[Event] = []

    async def _read() -> None:
        async for event in prov.stream():  # type: ignore[attr-defined]
            events.append(event)
            if needle in text_of(events):
                return

    await asyncio.wait_for(_read(), timeout=timeout)
    return events


def text_of(events: list[Event], channel: str = "assistant") -> str:
    return "".join(
        e.text for e in events if isinstance(e, ProviderOutput) and e.channel == channel
    )


# --------------------------------------------------------------------------- #
# Claude Code: persistent process
# --------------------------------------------------------------------------- #


async def test_claude_streams_text_deltas() -> None:
    """Token-level text lives in stream_event/content_block_delta/text_delta.

    Asserting on assembled text rather than a chunk count: the split between
    deltas is the agent's business, and pinning it would make the test brittle.
    """
    prov = build(ClaudeProvider, "claude")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("ping")
        events = await until_text(prov, "PONG")
    finally:
        await prov.stop()

    # Arrived as separate deltas, not one blob.
    deltas = [e for e in events if isinstance(e, ProviderOutput) and e.channel == "assistant"]
    assert len(deltas) >= 2
    assert text_of(events) == "PONG"


async def test_claude_reuses_one_process_across_turns() -> None:
    """The lifecycle that distinguishes Claude from Codex."""
    prov = build(ClaudeProvider, "claude")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        pid = prov._executor.pid

        await prov.send_prompt("first")
        await collect(prov, 3)
        await prov.send_prompt("second")
        await collect(prov, 3)

        assert prov._executor.pid == pid
        assert prov._executor.is_running()
    finally:
        await prov.stop()


async def test_claude_emits_command_sent_before_output() -> None:
    prov = build(ClaudeProvider, "claude")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("ping")
        events = await collect(prov, 2)
    finally:
        await prov.stop()

    sent = [e for e in events if isinstance(e, CommandSent)]
    assert sent and sent[0].text == "ping"


async def test_claude_separates_thinking_from_answer() -> None:
    prov = build(ClaudeProvider, "claude", "thinking")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("ping")
        events = await until_text(prov, "PONG")
    finally:
        await prov.stop()

    assert text_of(events, "thought") == "let me think"
    assert "PONG" in text_of(events, "assistant")


async def test_claude_reports_tool_use() -> None:
    prov = build(ClaudeProvider, "claude", "tool")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("read a file")
        events = await collect(prov, 3)
    finally:
        await prov.stop()

    tools = [e for e in events if isinstance(e, ToolCall)]
    assert tools and tools[0].tool == "Read"


async def test_claude_surfaces_turn_errors() -> None:
    prov = build(ClaudeProvider, "claude", "error")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("ping")
        events = await collect(prov, 1, kind=ProviderError)
    finally:
        await prov.stop()

    errors = [e for e in events if isinstance(e, ProviderError)]
    assert errors and "quota exceeded" in errors[0].message


async def test_claude_ignores_human_readable_noise() -> None:
    prov = build(ClaudeProvider, "claude", "noise")
    try:
        await asyncio.wait_for(prov.start(), timeout=30)
        await prov.send_prompt("ping")
        events = await until_text(prov, "PONG")
    finally:
        await prov.stop()

    assert "PONG" in text_of(events)


async def test_claude_send_before_start_is_rejected() -> None:
    with pytest.raises(ProviderFailure, match="not started"):
        await build(ClaudeProvider, "claude").send_prompt("too early")


# --------------------------------------------------------------------------- #
# Codex: one process per turn
# --------------------------------------------------------------------------- #


async def test_codex_streams_a_turn() -> None:
    prov = build(CodexProvider, "codex")
    try:
        await prov.start()
        await prov.send_prompt("ping")
        events = await collect(prov, 1)
    finally:
        await prov.stop()

    assert "PONG" in text_of(events)


async def test_codex_closes_stdin_so_the_turn_can_start() -> None:
    """``codex exec`` blocks on stdin until EOF, which once hung every real turn.

    The prompt travels in argv, so leaving stdin open buys nothing and costs the
    whole session.
    """
    prov = build(CodexProvider, "codex", "needs_eof")
    try:
        await prov.start()
        await prov.send_prompt("ping")
        events = await collect(prov, 1, timeout=15)
    finally:
        await prov.stop()

    assert "PONG" in text_of(events)


async def test_codex_captures_thread_id_for_continuity() -> None:
    """Without the thread id, every turn would start from an empty context."""
    prov = build(CodexProvider, "codex")
    try:
        await prov.start()
        await prov.send_prompt("ping")
        await collect(prov, 1)
        await asyncio.wait_for(_until(lambda: prov._thread_id is not None), timeout=10)
        assert prov._thread_id == "019fa9e7-thread"
    finally:
        await prov.stop()


async def test_codex_resumes_the_thread_on_the_next_turn() -> None:
    prov = build(CodexProvider, "codex")
    try:
        await prov.start()
        await prov.send_prompt("first")
        await collect(prov, 1)
        await asyncio.wait_for(_until(lambda: prov.status() is State.READY), timeout=15)

        await prov.send_prompt("second")
        # A fresh process, this time carrying `resume <thread_id>`.
        command = prov._executor.command
        assert "resume" in command
        assert "019fa9e7-thread" in command
    finally:
        await prov.stop()


async def test_codex_returns_to_ready_after_the_process_exits() -> None:
    """A turn is a process, so READY must follow its exit or nothing works twice."""
    prov = build(CodexProvider, "codex")
    try:
        await prov.start()
        await prov.send_prompt("ping")
        await collect(prov, 1)
        await asyncio.wait_for(_until(lambda: prov.status() is State.READY), timeout=15)
    finally:
        await prov.stop()


async def test_codex_unwraps_nested_error_messages() -> None:
    """The real failure captured here was an account error nested in JSON."""
    prov = build(CodexProvider, "codex", "authfail")
    try:
        await prov.start()
        await prov.send_prompt("ping")
        events = await collect(prov, 1, kind=ProviderError)
    finally:
        await prov.stop()

    errors = [e for e in events if isinstance(e, ProviderError)]
    assert errors
    # The useful sentence, not the raw JSON envelope.
    assert "not supported when using Codex with a ChatGPT account" in errors[0].message
    assert not errors[0].message.strip().startswith("{")


async def test_codex_reports_one_failure_once() -> None:
    """Codex sends ``error`` then ``turn.failed`` with the same text."""
    prov = build(CodexProvider, "codex", "authfail")
    errors: list[Event] = []
    try:
        await prov.start()
        await prov.send_prompt("ping")
        errors += await collect(prov, 1, kind=ProviderError, timeout=15)
        # Ask for a second one; the turn is already over, so this must time out.
        with pytest.raises(TimeoutError):
            errors += await collect(prov, 1, kind=ProviderError, timeout=2)
    finally:
        await prov.stop()

    assert len([e for e in errors if isinstance(e, ProviderError)]) == 1


async def test_codex_reports_tool_calls() -> None:
    prov = build(CodexProvider, "codex", "tool")
    try:
        await prov.start()
        await prov.send_prompt("list files")
        events = await collect(prov, 2)
    finally:
        await prov.stop()

    tools = [e for e in events if isinstance(e, ToolCall)]
    assert tools and "ls -la" in tools[0].detail


async def test_codex_refuses_concurrent_turns() -> None:
    prov = build(CodexProvider, "codex")
    try:
        await prov.start()
        await prov.send_prompt("first")
        with pytest.raises(ProviderFailure, match="already running"):
            await prov.send_prompt("second")
    finally:
        await prov.stop()


async def _until(predicate: object) -> None:
    while not predicate():  # type: ignore[operator]
        await asyncio.sleep(0.01)
