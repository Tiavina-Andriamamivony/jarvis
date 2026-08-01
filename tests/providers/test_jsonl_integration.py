"""Integration: the tier B adapters against the real binaries installed here.

Excluded from the default run. These exist because the fakes cannot catch what
the real processes do at their edges: ``codex exec`` blocking on stdin until EOF
hung every real turn while the whole fake-driven suite stayed green.

Run with:
    uv run pytest -m integration -v
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from jarvis.core.events import CommandSent, Event, ProviderError, ProviderOutput, ProviderState
from jarvis.providers.base import ProviderFailure, State
from jarvis.providers.jsonl.claude import ClaudeProvider
from jarvis.providers.jsonl.codex import CodexProvider
from jarvis.providers.registry import find

pytestmark = pytest.mark.integration

Guard = Callable[[Exception], None]

TURN_TIMEOUT = 240

PROVIDERS = {"claude": ClaudeProvider, "codex": CodexProvider}


@pytest.mark.parametrize("provider_id", list(PROVIDERS))
async def test_real_agent_answers_a_prompt(
    provider_id: str, tmp_path: Path, skip_if_account_problem: Guard
) -> None:
    """A prompt in, streamed text out, on the installed binary."""
    detected = find(provider_id)
    if detected is None:
        pytest.skip(f"{provider_id} is not installed")

    prov = PROVIDERS[provider_id](detected, cwd=tmp_path)
    seen: list[Event] = []
    try:
        try:
            await prov.start()
            await prov.send_prompt("Reply with exactly the word PONG and nothing else.")
        except ProviderFailure as exc:
            skip_if_account_problem(exc)
            raise

        async def read() -> None:
            assembled = ""
            started = False
            async for event in prov.stream():
                seen.append(event)
                if isinstance(event, CommandSent):
                    started = True
                elif isinstance(event, ProviderOutput) and event.channel == "assistant":
                    assembled += event.text
                    if "PONG" in assembled.upper():
                        return
                elif isinstance(event, ProviderError):
                    skip_if_account_problem(Exception(event.message))
                    return
                elif (
                    isinstance(event, ProviderState) and started and event.state == State.READY
                ):
                    return

        await asyncio.wait_for(read(), timeout=TURN_TIMEOUT)
    finally:
        await prov.stop()

    text = "".join(
        e.text for e in seen if isinstance(e, ProviderOutput) and e.channel == "assistant"
    )
    assert "PONG" in text.upper(), f"got: {text[:300]!r}"
