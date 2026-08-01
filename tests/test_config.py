"""Config precedence: defaults < file < environment < overrides."""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.core.config import Config, ConfigError, config_dir, load_config


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_missing_file_is_not_an_error(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "absent.toml", env={})
    assert cfg == Config()
    assert cfg.tts.enabled is True
    assert cfg.vad.silence_ms == 700


def test_flat_keys_from_the_spec_are_accepted(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        provider = "claude"
        tts = true
        stt = false
        voice = "Rachel"
        theme = "iron"
        vad = true
        """,
    )
    cfg = load_config(path, env={})
    assert cfg.provider == "claude"
    assert cfg.tts.enabled is True
    assert cfg.tts.voice == "Rachel"
    assert cfg.stt.enabled is False
    assert cfg.ui.theme == "iron"
    assert cfg.vad.enabled is True


def test_explicit_section_wins_over_flat_alias(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        voice = "Rachel"
        [tts]
        voice = "Adam"
        """,
    )
    assert load_config(path, env={}).tts.voice == "Adam"


def test_env_overrides_file(tmp_path: Path) -> None:
    path = write(tmp_path, 'provider = "claude"\ntts = true\n')
    cfg = load_config(path, env={"JARVIS_PROVIDER": "gemini", "JARVIS_TTS": "false"})
    assert cfg.provider == "gemini"
    assert cfg.tts.enabled is False


def test_overrides_beat_env_and_file(tmp_path: Path) -> None:
    path = write(tmp_path, 'provider = "claude"\n')
    cfg = load_config(
        path,
        env={"JARVIS_PROVIDER": "gemini"},
        overrides={"provider": "codex"},
    )
    assert cfg.provider == "codex"


def test_none_overrides_are_ignored(tmp_path: Path) -> None:
    # Unset CLI flags arrive as None and must not erase configured values.
    path = write(tmp_path, 'provider = "claude"\n')
    assert load_config(path, env={}, overrides={"provider": None}).provider == "claude"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", True),
        ("true", True),
        ("yes", True),
        ("on", True),
        ("0", False),
        ("false", False),
        ("no", False),
        ("off", False),
    ],
)
def test_env_booleans(raw: str, expected: bool) -> None:
    assert load_config(Path("/nonexistent"), env={"JARVIS_TTS": raw}).tts.enabled is expected


def test_unknown_env_vars_are_ignored() -> None:
    cfg = load_config(Path("/nonexistent"), env={"JARVIS_NOPE": "x", "OTHER": "y"})
    assert cfg == Config()


def test_invalid_toml_is_reported_with_path(tmp_path: Path) -> None:
    path = write(tmp_path, "provider = = broken")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(path, env={})


def test_unknown_key_is_rejected(tmp_path: Path) -> None:
    # extra="forbid": a typo should be loud, not silently ineffective.
    path = write(tmp_path, 'privider = "claude"\n')
    with pytest.raises(ConfigError):
        load_config(path, env={})


def test_out_of_range_value_is_rejected(tmp_path: Path) -> None:
    path = write(tmp_path, "[vad]\naggressiveness = 9\n")
    with pytest.raises(ConfigError):
        load_config(path, env={})


def test_per_provider_overrides(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        """
        [providers.claude]
        args = ["--model", "opus"]
        command = "/opt/claude/bin/claude"
        """,
    )
    cfg = load_config(path, env={})
    assert cfg.for_provider("claude").args == ("--model", "opus")
    assert cfg.for_provider("claude").command == "/opt/claude/bin/claude"
    # Unknown provider yields defaults rather than raising.
    assert cfg.for_provider("nope").command is None


def test_config_is_immutable() -> None:
    cfg = Config()
    with pytest.raises(Exception):  # noqa: B017 - pydantic raises ValidationError
        cfg.provider = "x"


def test_xdg_config_home_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", "/custom/xdg")
    assert config_dir() == Path("/custom/xdg/jarvis")
    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert config_dir() == Path.home() / ".config" / "jarvis"


def test_plugins_are_opt_in_by_default() -> None:
    assert load_config(Path("/nonexistent"), env={}).plugins.enabled == ()
