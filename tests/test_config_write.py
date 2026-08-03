"""Persisting one setting without rewriting the user's file.

Dumping the whole model back would replace a hand-written config -- comments,
ordering, deliberate omissions -- with a machine-generated one. These tests pin
that only the target line changes.
"""

from __future__ import annotations

from pathlib import Path

from jarvis.core.config import load_config, set_value


def test_creates_the_file_and_its_directory(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "config.toml"
    written = set_value("tts", "voice", "v123", target)

    assert written == target
    assert load_config(target).tts.voice == "v123"


def test_replaces_an_existing_value_in_place(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    target.write_text('provider = "claude"\n\n[tts]\nvoice = "old"\nenabled = true\n')

    set_value("tts", "voice", "new", target)
    text = target.read_text()

    assert 'voice = "new"' in text
    assert "old" not in text
    # Everything the user wrote is still there, in order.
    assert (
        text.index('provider = "claude"') < text.index("[tts]") < text.index("enabled = true")
    )


def test_adds_the_field_to_an_existing_section(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    target.write_text("[tts]\nenabled = true\n\n[vad]\nsilence_ms = 700\n")

    set_value("tts", "voice", "v9", target)
    cfg = load_config(target)

    assert cfg.tts.voice == "v9"
    # The next section is untouched, so the field went in the right block.
    assert cfg.vad.silence_ms == 700
    assert cfg.tts.enabled is True


def test_adds_a_missing_section(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    target.write_text('provider = "codex"\n')

    set_value("tts", "voice", "v7", target)
    cfg = load_config(target)

    assert (cfg.provider, cfg.tts.voice) == ("codex", "v7")


def test_comments_survive(tmp_path: Path) -> None:
    """The reason this is a line rewrite and not a serialise."""
    target = tmp_path / "config.toml"
    target.write_text('# my notes\n[tts]\n# why this voice\nvoice = "old"\n')

    set_value("tts", "voice", "new", target)
    text = target.read_text()

    assert "# my notes" in text
    assert "# why this voice" in text
