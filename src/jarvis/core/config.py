"""Configuration: defaults < file < environment < CLI flags.

Reads ``~/.config/jarvis/config.toml`` with stdlib ``tomllib`` and validates it
with pydantic. A missing file is normal, not an error: every setting has a
working default. See docs/adr/0006-config-and-plugins.md.

No secrets live in this file. API keys come from the environment or the system
keyring, because config.toml ends up in version-controlled dotfiles.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

APP_NAME = "jarvis"
ENV_PREFIX = "JARVIS_"


class ConfigError(Exception):
    """Raised when a config file exists but cannot be used."""


def config_dir() -> Path:
    """XDG-compliant config directory, honouring ``$XDG_CONFIG_HOME``."""
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / APP_NAME


def config_path() -> Path:
    return config_dir() / "config.toml"


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class VadConfig(_Base):
    """Voice activity detection. Local by design -- see ADR-0003."""

    enabled: bool = True
    aggressiveness: int = Field(default=2, ge=0, le=3)
    frame_ms: Literal[10, 20, 30] = 20
    # Silence before an utterance is considered finished and sent. Below ~400ms
    # normal speech pauses cut sentences in half.
    silence_ms: int = Field(default=700, ge=200, le=5000)
    # Speech shorter than this is treated as a cough or a door, not a prompt.
    min_speech_ms: int = Field(default=250, ge=0, le=5000)
    # Consecutive speech frames needed to start an utterance, so one frame of
    # noise cannot open one.
    onset_ms: int = Field(default=40, ge=0, le=1000)
    # Speech frames tolerated inside the trailing window without resetting the
    # silence clock, so a noise burst mid-pause does not keep a finished
    # sentence open.
    trailing_tolerance_ms: int = Field(default=40, ge=0, le=1000)
    # Learn the room's ambient level while silent and treat frames below it as
    # silence, before the VAD is even consulted. The fix for a noisy room where
    # webrtcvad reads the hum as intermittent speech.
    noise_floor: bool = True


class AudioConfig(_Base):
    sample_rate: int = Field(default=16_000, ge=8_000, le=48_000)
    input_device: str | int | None = None
    output_device: str | int | None = None


class SttConfig(_Base):
    enabled: bool = True
    model: str = "scribe_v2_realtime"
    language: str | None = None  # None lets ElevenLabs auto-detect
    # Stop uploading audio while the agent is speaking. On speakers the mic
    # hears the answer and transcribes it, which both interrupts the reply and
    # bills for the privilege. The duck is the other half of this: it holds
    # speech while the mic hears you, this holds the mic while speech plays.
    # Off suits a headset, where nothing loops back.
    pause_while_speaking: bool = True


class TtsConfig(_Base):
    enabled: bool = True
    # A voice *id*, not a display name: the API rejects "Rachel" with "a voice
    # with voice_id Rachel does not exist". The default is one a free key can
    # actually use, so a first `jarvis say` makes a sound. `jarvis voices` lists
    # the rest.
    voice: str = "EXAVITQu4vr4xnSDxMaL"  # Sarah, see voice/voices.py
    model: str = "eleven_flash_v2_5"
    # Pause playback while the mic is armed, to stop speakers feeding the mic
    # and to avoid transcribing our own voice (ADR-0007).
    duck_while_listening: bool = True
    # How long a held sentence may wait for silence before it is spoken anyway,
    # even into an open microphone. Silence is how a held sentence is released,
    # and a room that never goes quiet would otherwise swallow the whole answer.
    # The default is short on purpose: with speakers the mic hears the agent's
    # own voice, so a 10s hold reads as "text only" -- 1.5s keeps the answer
    # prompt without giving up the duck. 0 disables the watchdog and restores
    # the wait-forever behaviour.
    duck_max_ms: int = Field(default=1_500, ge=0, le=300_000)
    # How long a transient synthesis failure stays mute before the next sentence
    # retries. A network blip must not silence the rest of the session; a plan,
    # a key or a policy problem (see tts.is_terminal_failure) never retries, and
    # 0 disables retrying altogether.
    retry_after_ms: int = Field(default=5_000, ge=0, le=300_000)


class ProviderConfig(_Base):
    """Per-provider overrides, keyed by provider id in ``[providers.<id>]``."""

    args: tuple[str, ...] = ()
    env: dict[str, str] = Field(default_factory=dict)
    command: str | None = None


class UiConfig(_Base):
    theme: str = "iron"
    show_transcript: bool = True
    # Grace period to catch a misheard sentence before it reaches the agent.
    confirm_timeout_ms: int = Field(default=0, ge=0, le=10_000)


class PluginsConfig(_Base):
    """Plugins are opt-in: nothing loads unless named here (ADR-0006)."""

    enabled: tuple[str, ...] = ()


class Config(_Base):
    provider: str | None = None
    stt: SttConfig = SttConfig()
    tts: TtsConfig = TtsConfig()
    vad: VadConfig = VadConfig()
    audio: AudioConfig = AudioConfig()
    ui: UiConfig = UiConfig()
    plugins: PluginsConfig = PluginsConfig()
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)

    def for_provider(self, provider_id: str) -> ProviderConfig:
        return self.providers.get(provider_id, ProviderConfig())


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #

# Flat keys are accepted at top level for the ergonomics the spec asked for
# (`tts=true`, `voice="Rachel"`), then routed into their sections.
_FLAT_ALIASES: dict[str, tuple[str, str]] = {
    "tts": ("tts", "enabled"),
    "stt": ("stt", "enabled"),
    "vad": ("vad", "enabled"),
    "voice": ("tts", "voice"),
    "theme": ("ui", "theme"),
}

_ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "PROVIDER": ("provider",),
    "TTS": ("tts", "enabled"),
    "STT": ("stt", "enabled"),
    "VAD": ("vad", "enabled"),
    "VOICE": ("tts", "voice"),
    "THEME": ("ui", "theme"),
}

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})


def _coerce(raw: str) -> str | bool | int:
    low = raw.strip().lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    try:
        return int(raw)
    except ValueError:
        return raw


def _normalise_flat(data: dict[str, Any]) -> dict[str, Any]:
    """Move flat top-level keys into their sections, without clobbering them."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        target = _FLAT_ALIASES.get(key)
        if target is None or isinstance(value, dict):
            out[key] = value
            continue
        section, field = target
        existing = out.get(section)
        merged = dict(existing) if isinstance(existing, dict) else {}
        merged.setdefault(field, value)
        out[section] = merged
    # An explicit section always wins over its flat alias.
    for key, value in data.items():
        if isinstance(value, dict) and key in out:
            merged = dict(out[key]) if isinstance(out[key], dict) else {}
            merged.update(value)
            out[key] = merged
    return out


def _set_path(data: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    cursor = data
    for part in path[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor[path[-1]] = value


def _from_env(env: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, raw in env.items():
        if not name.startswith(ENV_PREFIX):
            continue
        key = name[len(ENV_PREFIX) :].upper()
        path = _ENV_ALIASES.get(key)
        if path is None:
            continue
        _set_path(out, path, _coerce(raw))
    return out


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in overlay.items():
        current = out.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            out[key] = _deep_merge(current, value)
        else:
            out[key] = value
    return out


def set_value(section: str | None, field: str, value: str, path: Path | None = None) -> Path:
    """Persist one setting, leaving the rest of the file as the user wrote it.

    A line rewrite rather than a full serialise: dumping the model back would
    replace a hand-written config -- comments, ordering, unset defaults made
    explicit -- with a machine-generated one. Only the target line is touched.

    ``section`` is ``None`` for a top-level key such as ``provider``, which TOML
    requires to sit above the first section header.

    Returns the file written.
    """
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""

    line = f'{field} = "{value}"'
    lines = existing.splitlines()

    def first_header(begin: int) -> int:
        return next(
            (i for i in range(begin, len(lines)) if lines[i].lstrip().startswith("[")),
            len(lines),
        )

    if section is None:
        # The region above the first header. ``start`` is one before it so the
        # search below can share the section path.
        start, end = -1, first_header(0)
    else:
        header = f"[{section}]"
        found = next((i for i, text in enumerate(lines) if text.strip() == header), None)
        if found is None:
            block = ["", header, line] if lines else [header, line]
            target.write_text("\n".join([*lines, *block]).lstrip("\n") + "\n", encoding="utf-8")
            return target
        start, end = found, first_header(found + 1)

    for index in range(start + 1, end):
        stripped = lines[index].strip()
        if stripped.startswith(f"{field} ") or stripped.startswith(f"{field}="):
            lines[index] = line
            break
    else:
        lines.insert(end, line)

    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def load_config(
    path: Path | None = None,
    *,
    overrides: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> Config:
    """Build a :class:`Config` applying defaults < file < env < overrides.

    Args:
        path: config file; defaults to :func:`config_path`. Absent is fine.
        overrides: highest-precedence values, normally from CLI flags.
        env: environment mapping; defaults to ``os.environ``.

    Raises:
        ConfigError: the file exists but is invalid TOML or fails validation.
    """
    target = path or config_path()
    data: dict[str, Any] = {}

    if target.is_file():
        try:
            data = tomllib.loads(target.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{target}: invalid TOML: {exc}") from exc
        except OSError as exc:
            raise ConfigError(f"{target}: cannot read: {exc}") from exc
        data = _normalise_flat(data)

    data = _deep_merge(data, _from_env(os.environ if env is None else env))
    if overrides:
        data = _deep_merge(data, {k: v for k, v in overrides.items() if v is not None})

    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{target}: {exc}") from exc
