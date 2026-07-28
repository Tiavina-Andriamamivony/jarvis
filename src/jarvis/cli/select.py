"""Interactive provider selection.

Kept apart from ``app.py`` so the choosing logic stays testable without a TTY:
:func:`resolve` is pure and takes the answer as an argument.
"""

from __future__ import annotations

from dataclasses import dataclass

import typer

from jarvis.providers.registry import DetectedProvider, Tier


class SelectionError(Exception):
    """The requested provider is not usable."""


@dataclass(frozen=True, slots=True)
class Choice:
    """A resolved selection, plus whether the user still owes a confirmation."""

    provider: DetectedProvider
    # True when the provider does something the user must consent to itself,
    # such as Bonsai uploading the working directory (ADR-0007).
    needs_consent: bool

    @property
    def warning(self) -> str | None:
        return self.provider.spec.warning


def resolve(
    found: list[DetectedProvider],
    *,
    requested: str | None = None,
    answer: str | None = None,
) -> Choice:
    """Pick a provider from ``found``.

    Precedence: an explicit ``requested`` id (CLI flag or config) wins; otherwise
    ``answer`` is interpreted as a menu entry -- either a 1-based index or a
    provider id, since typing "gemini" is as natural as typing "1".

    Args:
        found: detected providers, as returned by the registry.
        requested: provider id from ``--provider`` or config, if any.
        answer: raw text the user typed at the menu.

    Raises:
        SelectionError: nothing is installed, or the choice does not match.
    """
    if not found:
        raise SelectionError("no providers detected")

    by_id = {item.id: item for item in found}

    if requested:
        if requested not in by_id:
            available = ", ".join(by_id)
            raise SelectionError(
                f"provider {requested!r} not detected (available: {available})"
            )
        return _choice(by_id[requested])

    # A single provider needs no menu.
    if answer is None and len(found) == 1:
        return _choice(found[0])

    if answer is None:
        raise SelectionError("no selection made")

    text = answer.strip().lower()
    if not text:
        raise SelectionError("no selection made")

    if text in by_id:
        return _choice(by_id[text])

    if text.isdigit():
        index = int(text)
        if 1 <= index <= len(found):
            return _choice(found[index - 1])
        raise SelectionError(f"choose between 1 and {len(found)}")

    raise SelectionError(f"unknown provider {answer!r}")


def _choice(provider: DetectedProvider) -> Choice:
    return Choice(provider=provider, needs_consent=provider.spec.warning is not None)


# --------------------------------------------------------------------------- #
# Terminal rendering
# --------------------------------------------------------------------------- #

_TIER_COLOUR = {
    Tier.ACP: typer.colors.GREEN,
    Tier.JSONL: typer.colors.CYAN,
    Tier.PTY: typer.colors.YELLOW,
}


def render_menu(found: list[DetectedProvider]) -> None:
    """Print the numbered menu from the spec."""
    typer.secho("\nProviders détectés\n", bold=True)
    for index, item in enumerate(found, start=1):
        typer.echo(f"  [{index}] ", nl=False)
        typer.secho(f"{item.name:<14}", bold=True, nl=False)
        typer.secho(
            f"tier {item.spec.tier.value} {item.spec.tier.label}",
            fg=_TIER_COLOUR[item.spec.tier],
        )
        if item.spec.warning:
            typer.secho(f"      ! {item.spec.warning}", fg=typer.colors.YELLOW)
    typer.echo()


def prompt(found: list[DetectedProvider], *, requested: str | None = None) -> Choice:
    """Render the menu, read a choice, and confirm consent when required.

    Re-prompts on an invalid entry instead of exiting, so a typo is not fatal.
    """
    if requested or len(found) == 1:
        choice = resolve(found, requested=requested)
    else:
        render_menu(found)
        while True:
            try:
                choice = resolve(found, answer=typer.prompt("Choisir"))
                break
            except SelectionError as exc:
                typer.secho(f"  {exc}", fg=typer.colors.RED)

    if choice.needs_consent:
        # Jarvis relays the provider's warning; it never consents on your behalf.
        typer.secho(f"\n! {choice.warning}", fg=typer.colors.YELLOW, bold=True)
        if not typer.confirm("Continuer quand même ?", default=False):
            raise SelectionError("cancelled")

    return choice
