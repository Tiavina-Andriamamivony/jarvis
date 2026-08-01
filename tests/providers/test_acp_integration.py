"""Integration: the ACP adapter against the real agents installed here.

Excluded from the default run (`-m "not integration"`) because these need the
binaries, network access and a logged-in account. They exist because a fake agent
can only prove the adapter is self-consistent; only the real thing proves the
handshake in docs/PROVIDERS.md still holds.

Run with:
    uv run pytest -m integration -v
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from jarvis.core.events import CommandSent, Event, ProviderOutput, ProviderState
from jarvis.providers.acp.adapter import AcpProvider
from jarvis.providers.base import ProviderFailure, State
from jarvis.providers.registry import find

pytestmark = pytest.mark.integration

Guard = Callable[[Exception], None]

HANDSHAKE_TIMEOUT = 90
TURN_TIMEOUT = 180


@pytest.mark.parametrize("provider_id", ["gemini", "opencode"])
async def test_handshake_against_real_agent(
    provider_id: str, tmp_path: Path, skip_if_account_problem: Guard
) -> None:
    """The agent must still negotiate protocolVersion 1 and open a session."""
    detected = find(provider_id)
    if detected is None:
        pytest.skip(f"{provider_id} is not installed")

    prov = AcpProvider(detected, cwd=tmp_path)
    try:
        try:
            await asyncio.wait_for(prov.start(), timeout=HANDSHAKE_TIMEOUT)
        except ProviderFailure as exc:
            skip_if_account_problem(exc)
            raise
        assert prov.status() is State.READY
        # agentInfo is optional in the spec, but both agents send it today.
        assert prov.agent_info.get("name")
    finally:
        await prov.stop()


@pytest.mark.parametrize("provider_id", ["gemini", "opencode"])
async def test_real_agent_answers_a_prompt(
    provider_id: str, tmp_path: Path, skip_if_account_problem: Guard
) -> None:
    """End to end: a prompt in, streamed text out, on the real agent."""
    detected = find(provider_id)
    if detected is None:
        pytest.skip(f"{provider_id} is not installed")

    prov = AcpProvider(detected, cwd=tmp_path)
    chunks: list[Event] = []
    try:
        try:
            await asyncio.wait_for(prov.start(), timeout=HANDSHAKE_TIMEOUT)
        except ProviderFailure as exc:
            skip_if_account_problem(exc)
            raise
        await prov.send_prompt("Reply with exactly the word PONG and nothing else.")

        async def read() -> None:
            # Match on the accumulated text, not per event: real agents split
            # words across deltas ("P" then "ONG"), so a per-chunk check never
            # fires and the read hangs until the timeout.
            assembled = ""
            # start() queued a READY of its own, which is still in the stream. The
            # turn only counts as begun at its CommandSent, or the READY below
            # ends the read before the agent has said anything.
            started = False
            async for event in prov.stream():
                chunks.append(event)
                if isinstance(event, CommandSent):
                    started = True
                elif isinstance(event, ProviderOutput) and event.channel == "assistant":
                    assembled += event.text
                    if "PONG" in assembled.upper():
                        return
                # The turn finishing is also a terminal condition; without this a
                # refusal would wait out the full timeout.
                elif (
                    isinstance(event, ProviderState) and started and event.state == State.READY
                ):
                    return

        await asyncio.wait_for(read(), timeout=TURN_TIMEOUT)
    finally:
        await prov.stop()

    text = "".join(
        e.text for e in chunks if isinstance(e, ProviderOutput) and e.channel == "assistant"
    )
    assert "PONG" in text.upper(), f"got: {text[:300]!r}"
