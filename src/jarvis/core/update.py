"""Working out how Jarvis was installed, so it can update itself the same way.

There is no single right command. ``uv tool``, ``pipx`` and a distro package all
own their installs, and running the wrong one leaves two copies on the PATH
disagreeing about which is `jarvis`. So this module identifies the installer and
builds the plan; it never guesses.

Nothing here executes anything. The caller shows the plan and asks first --
these commands rewrite the binary the user is currently running.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE = "jarvis-cli"


@dataclass(frozen=True, slots=True)
class Plan:
    """How to update, and whether we can do it at all."""

    method: str
    commands: tuple[tuple[str, ...], ...] = ()
    source: Path | None = None
    # Set when the method is understood but must not be automated -- a distro
    # package being the obvious one.
    manual: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def possible(self) -> bool:
        return bool(self.commands)


def uv_receipt_path() -> Path:
    """Where ``uv tool`` records what it installed."""
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "uv" / "tools" / PACKAGE / "uv-receipt.toml"


def _read_receipt(path: Path) -> dict[str, object] | None:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    tool = data.get("tool")
    return tool if isinstance(tool, dict) else None


def _requirement(receipt: dict[str, object]) -> dict[str, object]:
    """The entry describing jarvis itself, ignoring any other requirement."""
    raw = receipt.get("requirements")
    entries = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    return next((r for r in entries if r.get("name") == PACKAGE), {})


def _extras(requirement: dict[str, object]) -> tuple[str, ...]:
    raw = requirement.get("extras")
    return tuple(str(e) for e in raw) if isinstance(raw, list) else ()


def _git_dirty(repo: Path) -> bool:
    """Whether the working tree has changes a pull would fight with."""
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(done.stdout.strip())


def _uv_plan(receipt: dict[str, object]) -> Plan:
    requirement = _requirement(receipt)
    directory = requirement.get("directory")

    if not isinstance(directory, str):
        # Installed from an index: uv already knows where to look.
        return Plan(method="uv tool", commands=(("uv", "tool", "upgrade", PACKAGE),))

    # A source checkout. `uv tool upgrade` would resolve against the index and
    # find nothing, so the update is: move the checkout, then reinstall from it.
    source = Path(directory)
    target = f"{PACKAGE}[{','.join(_extras(requirement))}]" if _extras(requirement) else PACKAGE
    reinstall = ("uv", "tool", "install", "--reinstall", "--from", str(source), target)

    if not (source / ".git").exists():
        return Plan(
            method="uv tool (local source)",
            commands=(reinstall,),
            source=source,
            warnings=(f"{source} is not a git checkout, so only the reinstall runs",),
        )

    warnings: tuple[str, ...] = ()
    commands: tuple[tuple[str, ...], ...] = (
        ("git", "-C", str(source), "pull", "--ff-only"),
        reinstall,
    )
    if _git_dirty(source):
        # Pulling onto local edits is how someone loses them to a conflict they
        # did not ask for. Reinstall what is already there instead.
        commands = (reinstall,)
        warnings = (f"{source} has uncommitted changes: skipping the pull",)

    return Plan(
        method="uv tool (git checkout)",
        commands=commands,
        source=source,
        warnings=warnings,
    )


def detect() -> Plan:
    """Work out how this copy of Jarvis was installed."""
    receipt = _read_receipt(uv_receipt_path())
    if receipt is not None:
        return _uv_plan(receipt)

    executable = Path(sys.argv[0]).resolve()
    if "pipx" in executable.parts and shutil.which("pipx"):
        return Plan(method="pipx", commands=(("pipx", "upgrade", PACKAGE),))

    if executable.is_relative_to(Path("/usr")):
        return Plan(
            method="system package",
            manual=(
                "installed by your distribution; update it with your package "
                "manager (pacman -Syu, apt upgrade, ...)"
            ),
        )

    if _in_virtualenv():
        return Plan(
            method="pip",
            commands=((sys.executable, "-m", "pip", "install", "--upgrade", PACKAGE),),
        )

    return Plan(
        method="unknown",
        manual=(
            "could not tell how jarvis was installed; reinstall with "
            f"uv tool install --reinstall '{PACKAGE}[voice,ui]'"
        ),
    )


def _in_virtualenv() -> bool:
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def run(command: tuple[str, ...]) -> int:
    """Run one step, streaming its output. Returns the exit code."""
    try:
        return subprocess.run(command, check=False).returncode
    except FileNotFoundError:
        return 127
    except OSError:
        return 1


def installed_version() -> str | None:
    """The version of the *installed* jarvis, which may not be this one.

    Read by running the binary rather than importing: after an update this
    process is still the old code, so ``__version__`` here would report the
    version that was just replaced.
    """
    binary = shutil.which("jarvis")
    if binary is None:
        return None
    try:
        done = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip().removeprefix("jarvis ") or None


__all__ = ["PACKAGE", "Plan", "detect", "installed_version", "run", "uv_receipt_path"]
