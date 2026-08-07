"""Detecting how Jarvis was installed.

Nothing here runs a real installer. What is pinned is the plan: running the
wrong installer's command leaves two copies on the PATH disagreeing about which
one is `jarvis`, and that is the failure this module exists to avoid.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jarvis.cli.app import app
from jarvis.core import update

runner = CliRunner()


def recorder(into: list[tuple[str, ...]], code: int = 0) -> Callable[[tuple[str, ...]], int]:
    """A stand-in for `update.run` that records instead of executing."""

    def fake(command: tuple[str, ...]) -> int:
        into.append(command)
        return code

    return fake


def write_receipt(tmp_path: Path, body: str) -> Path:
    target = tmp_path / "uv" / "tools" / update.PACKAGE / "uv-receipt.toml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


@pytest.fixture
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    return tmp_path


def test_an_index_install_just_upgrades(data_home: Path) -> None:
    write_receipt(data_home, f'[tool]\nrequirements = [{{ name = "{update.PACKAGE}" }}]\n')

    plan = update.detect()

    assert plan.commands == (("uv", "tool", "upgrade", update.PACKAGE),)


def test_a_git_checkout_pulls_then_reinstalls(
    data_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`uv tool upgrade` resolves against the index and would find nothing."""
    source = tmp_path / "checkout"
    (source / ".git").mkdir(parents=True)
    write_receipt(
        data_home,
        "[tool]\nrequirements = ["
        f'{{ name = "{update.PACKAGE}", extras = ["voice", "ui"], '
        f'directory = "{source}" }}]\n',
    )
    monkeypatch.setattr(update, "_pull_blocker", lambda repo: None)

    plan = update.detect()

    assert plan.commands[0] == ("git", "-C", str(source), "pull", "--ff-only")
    assert plan.commands[1] == (
        "uv",
        "tool",
        "install",
        "--reinstall",
        "--from",
        str(source),
        f"{update.PACKAGE}[voice,ui]",
    )


def test_uncommitted_changes_are_never_pulled_over(
    data_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Losing local edits to a surprise conflict is worse than not updating."""
    source = tmp_path / "checkout"
    (source / ".git").mkdir(parents=True)
    write_receipt(
        data_home,
        f'[tool]\nrequirements = [{{ name = "{update.PACKAGE}", directory = "{source}" }}]\n',
    )
    monkeypatch.setattr(update, "_pull_blocker", lambda repo: "has uncommitted changes")

    plan = update.detect()

    assert not any(command[0] == "git" for command in plan.commands)
    assert any("uncommitted" in warning for warning in plan.warnings)


def test_a_diverged_checkout_skips_the_pull(
    data_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local and upstream commits need a rebase or merge, which is a user call."""
    source = tmp_path / "checkout"
    (source / ".git").mkdir(parents=True)
    write_receipt(
        data_home,
        f'[tool]\nrequirements = [{{ name = "{update.PACKAGE}", directory = "{source}" }}]\n',
    )

    def fake_git(repo: Path, *args: str) -> str | None:
        return "1\t2" if "rev-list" in args else ""

    monkeypatch.setattr(update, "_git", fake_git)

    plan = update.detect()

    assert not any(command[0] == "git" for command in plan.commands)
    assert any("diverged" in warning for warning in plan.warnings)


def test_a_source_install_without_git_only_reinstalls(data_home: Path, tmp_path: Path) -> None:
    source = tmp_path / "plain"
    source.mkdir()
    write_receipt(
        data_home,
        f'[tool]\nrequirements = [{{ name = "{update.PACKAGE}", directory = "{source}" }}]\n',
    )

    plan = update.detect()

    assert plan.commands == (
        ("uv", "tool", "install", "--reinstall", "--from", str(source), update.PACKAGE),
    )


def test_a_distro_package_is_reported_never_touched(
    data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overwriting a pacman-managed file with pip is how a PATH ends up split."""
    monkeypatch.setattr(sys, "argv", ["/usr/bin/jarvis"])

    plan = update.detect()

    assert plan.possible is False
    assert "package manager" in plan.manual


def test_an_unknown_install_says_so_instead_of_guessing(
    data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["/opt/somewhere/jarvis"])
    monkeypatch.setattr(update, "_in_virtualenv", lambda: False)

    plan = update.detect()

    assert plan.possible is False
    assert "could not tell" in plan.manual


def test_a_broken_receipt_does_not_crash(data_home: Path) -> None:
    write_receipt(data_home, "this is not toml {{{")

    assert update.detect() is not None  # falls through to the other detectors


# -- the command ------------------------------------------------------------- #


def test_check_shows_the_plan_and_runs_nothing(
    data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_receipt(data_home, f'[tool]\nrequirements = [{{ name = "{update.PACKAGE}" }}]\n')
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(update, "run", recorder(ran))

    result = runner.invoke(app, ["update", "--check"])

    assert result.exit_code == 0
    assert "uv tool upgrade" in result.output
    assert ran == []


def test_declining_the_prompt_runs_nothing(
    data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_receipt(data_home, f'[tool]\nrequirements = [{{ name = "{update.PACKAGE}" }}]\n')
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(update, "run", recorder(ran))

    result = runner.invoke(app, ["update"], input="n\n")

    assert result.exit_code == 0
    assert ran == []


def test_yes_runs_every_step_in_order(data_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_receipt(data_home, f'[tool]\nrequirements = [{{ name = "{update.PACKAGE}" }}]\n')
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(update, "run", recorder(ran))
    monkeypatch.setattr(update, "installed_version", lambda: "9.9.9")

    result = runner.invoke(app, ["update", "--yes"])

    assert result.exit_code == 0
    assert ran == [("uv", "tool", "upgrade", update.PACKAGE)]
    assert "9.9.9" in result.output


def test_a_failing_step_stops_the_rest(
    data_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed pull must not be followed by a reinstall of the old tree."""
    source = tmp_path / "checkout"
    (source / ".git").mkdir(parents=True)
    write_receipt(
        data_home,
        f'[tool]\nrequirements = [{{ name = "{update.PACKAGE}", directory = "{source}" }}]\n',
    )
    monkeypatch.setattr(update, "_pull_blocker", lambda repo: None)
    ran: list[tuple[str, ...]] = []

    def failing(command: tuple[str, ...]) -> int:
        ran.append(command)
        return 1

    monkeypatch.setattr(update, "run", failing)

    result = runner.invoke(app, ["update", "--yes"])

    assert result.exit_code == 1
    assert len(ran) == 1  # the reinstall never happened


def test_a_distro_install_exits_cleanly_with_advice(
    data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Having Jarvis from a distro is valid, so this is advice and not an error."""
    monkeypatch.setattr(sys, "argv", ["/usr/bin/jarvis"])

    result = runner.invoke(app, ["update"])

    assert result.exit_code == 0
    assert "package manager" in result.output
