"""Voice catalogue.

The TTS endpoint takes a voice **id**, not a display name: sending "Rachel" is
answered with "a voice with voice_id Rachel does not exist". Users think in names,
so this module resolves one to the other.

Two sources, in order:

1. the account's own voices, listed over HTTP when the key allows it;
2. a built-in table of public ids, used when the key lacks ``voices_read``.

The built-in table exists because a scoped key -- one granted only text-to-speech
and speech-to-text -- cannot list anything, and refusing to name a single voice in
that case would be worse than a short static list.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

VOICES_URL = "https://api.elevenlabs.io/v1/voices"


@dataclass(frozen=True, slots=True)
class Voice:
    voice_id: str
    name: str
    labels: str = ""
    # Measured, not assumed: several public voices answer a free key with "Free
    # users cannot use library voices via the API", and the default must not be
    # one of them.
    free: bool = False

    @property
    def summary(self) -> str:
        return f"{self.name}  {self.labels}".strip()


# Public ElevenLabs voice ids. ``free`` was established by synthesising one word
# with each of them on a free key (see docs/ROADMAP.md).
BUILTIN = (
    Voice("EXAVITQu4vr4xnSDxMaL", "Sarah", "female · soft", free=True),
    Voice("ErXwobaYiN019PkySvjV", "Antoni", "male · well-rounded", free=True),
    Voice("VR6AewLTigWG4xSOukaG", "Arnold", "male · crisp", free=True),
    Voice("pNInz6obpgDQGcFmaJgB", "Adam", "male · deep · narration", free=True),
    Voice("21m00Tcm4TlvDq8ikWAM", "Rachel", "female · calm · narration"),
    Voice("AZnzlk1XvdvUeBnXmlld", "Domi", "female · strong"),
    Voice("MF3mGyEYCl7XYWbV9V6O", "Elli", "female · emotional"),
    Voice("TxGEqnHWrfWFTfGW9XjX", "Josh", "male · deep"),
    Voice("yoZ06aMxZJJ28mfd3POQ", "Sam", "male · raspy"),
)

# The shipped default. Free-tier usable, so a first `jarvis say` produces sound
# rather than a subscription error.
DEFAULT_VOICE = BUILTIN[0].voice_id


class VoiceLookupError(Exception):
    """The catalogue could not be fetched."""


def fetch(key: str, *, timeout: float = 15) -> list[Voice]:
    """List the account's voices.

    Raises:
        VoiceLookupError: the key lacks ``voices_read``, or the call failed.
    """
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - httpx ships with the extra
        raise VoiceLookupError("httpx is not installed; install jarvis[voice]") from exc

    try:
        response = httpx.get(VOICES_URL, headers={"xi-api-key": key}, timeout=timeout)
    except Exception as exc:
        raise VoiceLookupError(f"cannot reach ElevenLabs: {exc}") from exc

    if response.status_code == 401:
        raise VoiceLookupError(
            "this API key cannot list voices (missing the voices_read permission)"
        )
    if response.status_code != 200:
        raise VoiceLookupError(f"ElevenLabs answered {response.status_code}")

    payload = response.json()
    items = payload.get("voices") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise VoiceLookupError("unexpected answer shape from ElevenLabs")

    return [voice for voice in (_parse(item) for item in items) if voice is not None]


def _parse(item: object) -> Voice | None:
    if not isinstance(item, dict):
        return None
    voice_id, name = item.get("voice_id"), item.get("name")
    if not isinstance(voice_id, str) or not isinstance(name, str):
        return None
    labels = item.get("labels")
    described = (
        " · ".join(str(value) for value in labels.values() if value)
        if isinstance(labels, dict)
        else ""
    )
    # A voice the account itself owns is usable by definition, so it carries the
    # same "no subscription problem" marker as the free public ones.
    return Voice(voice_id=voice_id, name=name, labels=described, free=True)


def catalogue(key: str | None) -> tuple[list[Voice], str | None]:
    """Best available list of voices, plus why it is the fallback if it is.

    Never raises: a voice list is a convenience, and failing to fetch it must not
    stop someone from setting an id by hand.
    """
    if not key:
        return list(BUILTIN), "no API key: showing the public voices"
    try:
        found = fetch(key)
    except VoiceLookupError as exc:
        return list(BUILTIN), f"{exc}; showing the public voices"
    if not found:
        return list(BUILTIN), "the account has no voices of its own"
    return found, None


def resolve(wanted: str, available: list[Voice]) -> str:
    """Turn a name, an index or an id into an id.

    Passing an unknown value through unchanged is deliberate: the catalogue may be
    a fallback list, so a valid id the account owns must not be rejected here.
    """
    text = wanted.strip()
    if text.isdigit():
        index = int(text) - 1
        if 0 <= index < len(available):
            return available[index].voice_id
    for voice in available:
        if text.lower() == voice.name.lower():
            return voice.voice_id
    return text
