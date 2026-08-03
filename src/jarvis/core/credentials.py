"""API keys, kept out of ``config.toml``.

ADR-0003 puts the key in the environment or a keyring, never in the config file:
that file ends up in a dotfiles repository. ``jarvis setup`` still has to persist
it somewhere, so this is the middle ground -- a separate ``0600`` file next to the
config, in ``KEY=value`` form so a shell can source it too:

    set -a; source ~/.config/jarvis/credentials; set +a

The environment always wins, so exporting the key keeps working unchanged.
"""

from __future__ import annotations

import os
from pathlib import Path

from jarvis.core.config import config_dir


def credentials_path() -> Path:
    return config_dir() / "credentials"


def read_key(name: str, path: Path | None = None) -> str | None:
    """Read one key from the credentials file. Missing or unreadable is None."""
    target = path or credentials_path()
    try:
        text = target.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        field, sep, value = line.partition("=")
        if sep and field.strip() == name:
            return value.strip().strip("\"'") or None
    return None


def write_key(name: str, value: str, path: Path | None = None) -> Path:
    """Store one key, replacing any previous value. Returns the file written."""
    target = path or credentials_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    kept = [
        line
        for line in (
            target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
        )
        if line.partition("=")[0].strip() != name
    ]
    body = "\n".join([*kept, f"{name}={value}"]) + "\n"

    # Created 0600 rather than written then chmod'ed: the window in between is
    # exactly when a world-readable secret sits on disk.
    handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(body)
    target.chmod(0o600)  # the mode above only applies when the file is created
    return target


def masked(key: str) -> str:
    """A key rendered safe to print: enough to recognise, not enough to use."""
    return f"{key[:6]}…{key[-4:]}" if len(key) > 14 else "…"
