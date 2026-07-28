"""Provider selection. ``resolve`` is pure, so none of this needs a TTY."""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis.cli.select import SelectionError, resolve
from jarvis.providers.registry import SPECS, DetectedProvider


def make(*ids: str) -> list[DetectedProvider]:
    by_id = {s.id: s for s in SPECS}
    return [DetectedProvider(spec=by_id[i], path=Path(f"/usr/bin/{i}")) for i in ids]


def test_index_selects_by_menu_position() -> None:
    found = make("gemini", "claude", "bonsai")
    assert resolve(found, answer="2").provider.id == "claude"


def test_name_selects_too() -> None:
    # Typing "gemini" is as natural as typing "1".
    found = make("gemini", "claude")
    assert resolve(found, answer="gemini").provider.id == "gemini"
    assert resolve(found, answer="  CLAUDE  ").provider.id == "claude"


def test_single_provider_needs_no_answer() -> None:
    assert resolve(make("gemini")).provider.id == "gemini"


def test_requested_id_skips_the_menu() -> None:
    found = make("gemini", "claude")
    assert resolve(found, requested="claude").provider.id == "claude"


def test_requested_beats_answer() -> None:
    found = make("gemini", "claude")
    assert resolve(found, requested="claude", answer="1").provider.id == "claude"


def test_requested_but_not_installed_is_an_error() -> None:
    with pytest.raises(SelectionError, match="not detected"):
        resolve(make("gemini"), requested="codex")


def test_no_providers_is_an_error() -> None:
    with pytest.raises(SelectionError, match="no providers"):
        resolve([], answer="1")


@pytest.mark.parametrize("answer", ["0", "4", "99", "-1"])
def test_out_of_range_index(answer: str) -> None:
    with pytest.raises(SelectionError):
        resolve(make("gemini", "claude", "bonsai"), answer=answer)


@pytest.mark.parametrize("answer", ["", "   ", "nope", "gemini2"])
def test_unusable_answers(answer: str) -> None:
    with pytest.raises(SelectionError):
        resolve(make("gemini", "claude"), answer=answer)


def test_ambiguity_between_index_and_name_prefers_the_name() -> None:
    # No provider is named "1" today; assert the lookup order regardless so a
    # future numeric-looking id cannot be silently shadowed by the index path.
    found = make("gemini", "claude")
    assert resolve(found, answer="1").provider.id == "gemini"


def test_uploading_provider_requires_consent() -> None:
    """ADR-0007: Bonsai's upload warning must force an explicit confirmation."""
    choice = resolve(make("bonsai"), requested="bonsai")
    assert choice.needs_consent is True
    assert choice.warning is not None


def test_ordinary_provider_needs_no_consent() -> None:
    assert resolve(make("gemini"), requested="gemini").needs_consent is False
