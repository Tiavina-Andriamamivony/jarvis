"""Isolation the whole suite depends on.

Jarvis reads two things from outside the repository: ``$XDG_CONFIG_HOME`` for
config.toml and the credentials file next to it. Without this fixture the tests
read the developer's real ones, so "no API key" tests pass on a clean machine
and fail on the machine that actually ran ``jarvis setup`` -- which is exactly
backwards, since that is the machine doing the development.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.voice.stt import API_KEY_ENV


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point config and credentials at an empty directory, and unset the key."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv(API_KEY_ENV, raising=False)
