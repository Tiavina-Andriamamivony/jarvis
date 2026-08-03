"""``jarvis setup``, driven through the CLI with typed answers.

The interesting property is where each answer lands: the key in a 0600 file, the
voice and the provider in config.toml, and never the key in config.toml
(ADR-0003).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from jarvis.cli.app import app
from jarvis.core.config import load_config
from jarvis.core.credentials import read_key
from jarvis.providers.registry import SPECS, DetectedProvider, Tier

runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point config, credentials and detection somewhere harmless."""
    from jarvis.cli import app as cli
    from jarvis.core import credentials

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.setattr(cli, "detect", lambda **_: [fake_provider()])
    # The catalogue must not reach the network for a test with a key in it.
    monkeypatch.setattr(
        credentials, "credentials_path", lambda: tmp_path / "jarvis/credentials"
    )
    from jarvis.voice import voices

    monkeypatch.setattr(voices, "fetch", lambda key, **kw: [])
    return tmp_path


def fake_provider() -> DetectedProvider:
    spec = next(s for s in SPECS if s.tier is Tier.ACP)
    return DetectedProvider(spec=spec, path=Path("/usr/bin/fake"))


def run(answers: list[str], config: Path) -> str:
    result = runner.invoke(
        app, ["setup", "--config", str(config)], input="\n".join(answers) + "\n"
    )
    assert result.exit_code == 0, result.output
    return result.output


def test_it_writes_the_key_the_voice_and_the_provider(isolated: Path) -> None:
    config = isolated / "config.toml"
    spec = fake_provider()

    run(["sk_secret_key_value", "2", "1"], config)

    cfg = load_config(config)
    assert cfg.tts.voice  # a real id, whichever the catalogue offered second
    assert cfg.provider == spec.id
    assert read_key("ELEVENLABS_API_KEY") == "sk_secret_key_value"


def test_the_key_never_lands_in_the_config_file(isolated: Path) -> None:
    """config.toml ends up in dotfiles repositories. The key must not."""
    config = isolated / "config.toml"
    # A voice is chosen too, so the file exists and the assertion means something.
    run(["sk_secret_key_value", "1", ""], config)
    assert "sk_secret_key_value" not in config.read_text()


def test_empty_answers_change_nothing(isolated: Path) -> None:
    config = isolated / "config.toml"
    config.write_text('provider = "claude"\n\n[tts]\nvoice = "kept"\n')

    run(["", "", ""], config)

    cfg = load_config(config)
    assert (cfg.provider, cfg.tts.voice) == ("claude", "kept")
    assert read_key("ELEVENLABS_API_KEY") is None


def test_a_voice_can_be_named_rather_than_numbered(isolated: Path) -> None:
    config = isolated / "config.toml"
    run(["", "Rachel", ""], config)
    assert load_config(config).tts.voice == "21m00Tcm4TlvDq8ikWAM"


def test_an_unknown_provider_fails_loudly(isolated: Path) -> None:
    config = isolated / "config.toml"
    result = runner.invoke(
        app, ["setup", "--config", str(config)], input="\n\nnot-a-provider\n"
    )
    assert result.exit_code == 1
    # The earlier steps still ran, so a later refusal must not erase them.
    assert "not-a-provider" in result.output


def test_no_provider_detected_is_not_fatal(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jarvis.cli import app as cli

    monkeypatch.setattr(cli, "detect", lambda **_: [])
    config = isolated / "config.toml"
    output = run(["", "1"], config)

    assert "none detected" in output
    assert load_config(config).tts.voice
