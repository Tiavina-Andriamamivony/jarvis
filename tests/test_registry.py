"""Provider detection, driven entirely by a fake PATH so CI needs no agents."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from jarvis.providers.registry import SPECS, Capabilities, Tier, detect, find


@pytest.fixture
def fake_path(tmp_path: Path) -> Callable[..., str]:
    """Build a PATH containing chosen executables."""

    def _build(*names: str) -> str:
        bindir = tmp_path / "bin"
        bindir.mkdir(exist_ok=True)
        for name in names:
            exe = bindir / name
            exe.write_text("#!/bin/sh\n")
            exe.chmod(0o755)
        return str(bindir)

    return _build


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX exec bits")
def test_detects_only_what_is_installed(fake_path: Callable[..., str]) -> None:
    found = detect(path_env=fake_path("gemini", "claude"))
    assert {f.id for f in found} == {"gemini", "claude"}


def test_empty_path_finds_nothing(fake_path: Callable[..., str]) -> None:
    assert detect(path_env=fake_path()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX exec bits")
def test_results_are_ordered_richest_tier_first(fake_path: Callable[..., str]) -> None:
    found = detect(path_env=fake_path("bonsai", "claude", "gemini", "codex", "opencode"))
    tiers = [f.spec.tier for f in found]
    assert tiers == sorted(tiers, key=lambda t: t.value)
    assert tiers[0] is Tier.ACP
    assert tiers[-1] is Tier.PTY


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX exec bits")
def test_executable_alias_is_matched(fake_path: Callable[..., str]) -> None:
    # Some installs expose `claude-code` rather than `claude`.
    found = detect(path_env=fake_path("claude-code"))
    assert [f.id for f in found] == ["claude"]
    assert found[0].path.name == "claude-code"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX exec bits")
def test_config_command_override_by_absolute_path(
    tmp_path: Path, fake_path: Callable[..., str]
) -> None:
    custom = tmp_path / "elsewhere" / "my-claude"
    custom.parent.mkdir(parents=True)
    custom.write_text("#!/bin/sh\n")
    custom.chmod(0o755)

    found = detect(path_env=fake_path(), commands={"claude": str(custom)})
    assert [f.path for f in found] == [custom]


def test_absolute_override_not_found_is_skipped(fake_path: Callable[..., str]) -> None:
    found = detect(path_env=fake_path(), commands={"claude": "/nope/missing"})
    assert found == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX exec bits")
def test_find_single_provider(fake_path: Callable[..., str]) -> None:
    path = fake_path("gemini")
    assert find("gemini", path_env=path) is not None
    assert find("codex", path_env=path) is None
    assert find("not-a-provider", path_env=path) is None


def test_every_spec_is_coherent() -> None:
    ids = [s.id for s in SPECS]
    assert len(ids) == len(set(ids)), "provider ids must be unique"
    for spec in SPECS:
        assert spec.executables, f"{spec.id} needs at least one executable"
        assert spec.name and spec.notes, f"{spec.id} must document itself"


def test_capabilities_match_what_was_measured() -> None:
    """Guards docs/PROVIDERS.md against silent drift."""
    by_id = {s.id: s for s in SPECS}

    # Tier A: full capability set, verified over ACP handshakes.
    for pid in ("gemini", "opencode"):
        caps = by_id[pid].capabilities
        assert caps.permission_prompts and caps.structured_diff and caps.persistent_session

    # Claude keeps stdin open, so the session survives across turns.
    assert by_id["claude"].capabilities.persistent_session is True
    # `codex exec` is one turn per process; continuity is thread_id resume.
    assert by_id["codex"].capabilities.persistent_session is False
    # Neither tier B provider exposes structured permission prompts.
    assert by_id["claude"].capabilities.permission_prompts is False
    assert by_id["codex"].capabilities.permission_prompts is False
    # Tier C scrapes ANSI: no token streaming, no structured anything.
    bonsai = by_id["bonsai"].capabilities
    assert not bonsai.token_streaming and not bonsai.structured_tool_calls


def test_data_exfiltrating_provider_carries_a_warning() -> None:
    """Bonsai uploads the working directory; the user must see that (ADR-0007)."""
    bonsai = next(s for s in SPECS if s.id == "bonsai")
    assert bonsai.warning is not None
    assert "upload" in bonsai.warning.lower()


def test_no_spec_enables_auto_approval() -> None:
    """ADR-0007: Jarvis never adds a flag that bypasses provider permissions."""
    forbidden = (
        "--yolo",
        "--auto",
        "-y",
        "--dangerously-skip-permissions",
        "--allow-dangerously-skip-permissions",
        "--approval-mode",
    )
    for spec in SPECS:
        assert not set(spec.args) & set(forbidden), f"{spec.id} must not auto-approve"


def test_capability_summary_is_human_readable() -> None:
    assert Capabilities().summary() == "text only"
    assert "stream" in Capabilities(token_streaming=True).summary()
