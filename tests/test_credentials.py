"""The API key store.

Two things matter: the file is not world-readable, and the environment still
wins over it -- an exported key must keep overriding whatever setup wrote
(ADR-0003).
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from jarvis.core.credentials import masked, read_key, write_key


def test_a_stored_key_reads_back(tmp_path: Path) -> None:
    target = tmp_path / "credentials"
    write_key("ELEVENLABS_API_KEY", "sk_abc", target)
    assert read_key("ELEVENLABS_API_KEY", target) == "sk_abc"


def test_the_file_is_not_world_readable(tmp_path: Path) -> None:
    target = tmp_path / "credentials"
    write_key("ELEVENLABS_API_KEY", "sk_abc", target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_writing_again_replaces_rather_than_appends(tmp_path: Path) -> None:
    target = tmp_path / "credentials"
    write_key("ELEVENLABS_API_KEY", "old", target)
    write_key("OTHER", "kept", target)
    write_key("ELEVENLABS_API_KEY", "new", target)

    assert read_key("ELEVENLABS_API_KEY", target) == "new"
    assert read_key("OTHER", target) == "kept"
    assert "old" not in target.read_text()


def test_a_missing_file_is_not_an_error(tmp_path: Path) -> None:
    assert read_key("ELEVENLABS_API_KEY", tmp_path / "nope") is None


def test_quotes_and_spacing_are_tolerated(tmp_path: Path) -> None:
    """A shell-sourced file often has them; refusing would be pedantic."""
    target = tmp_path / "credentials"
    target.write_text('ELEVENLABS_API_KEY = "sk_quoted"\n')
    assert read_key("ELEVENLABS_API_KEY", target) == "sk_quoted"


def test_the_environment_wins_over_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jarvis.core import credentials
    from jarvis.voice.stt import api_key

    target = tmp_path / "credentials"
    write_key("ELEVENLABS_API_KEY", "from_file", target)
    monkeypatch.setattr(credentials, "credentials_path", lambda: target)

    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    assert api_key() == "from_file"

    monkeypatch.setenv("ELEVENLABS_API_KEY", "from_env")
    assert api_key() == "from_env"


def test_a_masked_key_cannot_be_used() -> None:
    assert masked("sk_1234567890abcdef") == "sk_123…cdef"
    assert "shortkey" not in masked("shortkey")
