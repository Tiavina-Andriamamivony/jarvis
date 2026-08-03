"""Voice catalogue and resolution.

The important behaviour is resolution: users type "Rachel" or "3", the API needs
an id, and an unknown value must pass through rather than be rejected -- the
catalogue may be the fallback list, so an id the account owns is not in it.
"""

from __future__ import annotations

from typing import Any

import pytest

from jarvis.voice import voices as catalogue
from jarvis.voice.voices import BUILTIN, Voice, VoiceLookupError, resolve

httpx = pytest.importorskip("httpx")


def test_a_name_resolves_to_an_id() -> None:
    assert resolve("Rachel", list(BUILTIN)) == "21m00Tcm4TlvDq8ikWAM"
    assert resolve("  rachel  ", list(BUILTIN)) == "21m00Tcm4TlvDq8ikWAM"


def test_the_default_voice_works_on_a_free_plan() -> None:
    """Measured: several public voices refuse a free key. The default must not."""
    default = next(v for v in BUILTIN if v.voice_id == catalogue.DEFAULT_VOICE)
    assert default.free is True


def test_account_voices_are_never_marked_as_needing_a_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = httpx.Client(
        transport=transport(200, {"voices": [{"voice_id": "v", "name": "N"}]})
    )
    monkeypatch.setattr(httpx, "get", lambda url, **kw: client.get(url, **kw))
    assert catalogue.fetch("key")[0].free is True


def test_a_menu_number_resolves_too() -> None:
    assert resolve("1", list(BUILTIN)) == BUILTIN[0].voice_id
    assert resolve("4", list(BUILTIN)) == BUILTIN[3].voice_id


def test_an_unknown_value_passes_through() -> None:
    """The list may be the fallback, so a real id must not be refused here."""
    assert resolve("abc123notinthelist", list(BUILTIN)) == "abc123notinthelist"
    # Out of range behaves the same way rather than raising.
    assert resolve("99", list(BUILTIN)) == "99"


def transport(status: int, payload: Any) -> Any:
    # ``httpx`` arrives through importorskip, so it is a value here, not a
    # module a type annotation can name.
    def handler(request: Any) -> Any:
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handler)


def test_fetch_parses_the_account_voices(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "voices": [
            {"voice_id": "v1", "name": "Mine", "labels": {"gender": "female", "age": "young"}},
            {"voice_id": "v2", "name": "Other", "labels": {}},
            {"not": "a voice"},
        ]
    }
    client = httpx.Client(transport=transport(200, payload))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: client.get(url, **kw))

    found = catalogue.fetch("key")
    assert [(v.voice_id, v.name) for v in found] == [("v1", "Mine"), ("v2", "Other")]
    assert "female" in found[0].labels


def test_a_scoped_key_falls_back_to_the_public_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key granted only TTS/STT cannot list anything; refusing to name a voice
    then would be worse than a short static list."""
    client = httpx.Client(transport=transport(401, {"detail": "missing voices_read"}))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: client.get(url, **kw))

    found, note = catalogue.catalogue("key")
    assert found == list(BUILTIN)
    assert note and "voices_read" in note


def test_no_key_still_lists_something() -> None:
    found, note = catalogue.catalogue(None)
    assert found == list(BUILTIN)
    assert note and "no API key" in note


def test_fetch_reports_a_permission_problem_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    client = httpx.Client(transport=transport(401, {}))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: client.get(url, **kw))
    with pytest.raises(VoiceLookupError, match="voices_read"):
        catalogue.fetch("key")


def test_summary_is_readable() -> None:
    assert Voice("id", "Rachel", "female · calm").summary == "Rachel  female · calm"
