"""The phase 2 demonstration command, end to end.

``_send`` is exercised against the fake ACP agent, so the whole path -- adapter,
event stream, turn-completion detection, printing -- runs for real. Only the
process is fake, and it speaks genuine ACP.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from jarvis.cli.app import _send
from jarvis.providers.registry import ACP_CAPS, DetectedProvider, ProviderSpec, Tier

AGENT = Path(__file__).parent / "providers" / "fake_acp_agent.py"


def detected(mode: str = "normal") -> DetectedProvider:
    spec = ProviderSpec(
        id="fake",
        name="Fake Agent",
        tier=Tier.ACP,
        executables=("python",),
        args=(str(AGENT), mode),
        capabilities=ACP_CAPS,
        notes="test double",
    )
    return DetectedProvider(spec=spec, path=Path(sys.executable))


def run(mode: str = "normal", *, thoughts: bool = False) -> bool:
    return asyncio.run(
        asyncio.wait_for(_send(detected(mode), "hello", thoughts=thoughts), timeout=30)
    )


def test_streams_the_answer_and_returns_to_the_prompt(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The turn must end on READY: a live session never closes its stream."""
    failed = run()
    assert failed is False
    assert "Hello world" in capsys.readouterr().out


def test_thoughts_are_hidden_unless_asked(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("thought") is False
    assert "thinking hard" not in capsys.readouterr().out

    assert run("thought", thoughts=True) is False
    assert "thinking hard" in capsys.readouterr().out


def test_provider_error_sets_a_failing_exit_status(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("error") is True
    assert capsys.readouterr().err.strip()
