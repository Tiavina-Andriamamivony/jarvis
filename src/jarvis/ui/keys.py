"""Keyboard shortcuts, as data.

Separate from the app so the bindings can be asserted without a terminal, and so
the terminal collisions ADR-0004 predicted are documented in one place rather
than scattered through the widget tree.

Two of them collide with the terminal. ADR-0004 predicted both; both were then
measured through a real PTY (see docs/ROADMAP.md), and the results differ:

``Ctrl+M`` is **unreachable**, not merely ambiguous. It is byte-identical to
``Enter`` (both ``\\r``), and Textual resolves that byte to ``enter``, so a
``ctrl+m`` binding never fires at all. Binding ``enter`` instead would mute on
every submitted line. So the spec's key is kept as documentation of intent and
``F2`` is the binding that actually works.

``Ctrl+S`` **does** arrive: Textual clears ``IXON``/``IXOFF`` on the tty, so XOFF
never reaches the line discipline. ``F3`` is kept anyway, because a multiplexer
or an outer shell can re-enable flow control on the way in.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Key:
    """One shortcut: what it is bound to, what it does, and what it collides with."""

    key: str
    action: str
    description: str
    alias: str | None = None
    collision: str | None = None

    @property
    def keys(self) -> tuple[str, ...]:
        return (self.key, self.alias) if self.alias else (self.key,)

    @property
    def label(self) -> str:
        """What the footer shows: the alias when the primary key is unreliable.

        Advertising ``^M`` would promise a keystroke the terminal may never
        deliver, so a colliding key is shown by its alias instead.
        """
        shown = self.alias if self.collision and self.alias else self.key
        return f"^{shown[5:].upper()}" if shown.startswith("ctrl+") else shown


KEYS = (
    Key("ctrl+c", "quit", "quit"),
    Key(
        "ctrl+m",
        "toggle_mute",
        "mute",
        alias="f2",
        collision="Ctrl+M is byte-identical to Enter and never fires; use F2",
    ),
    Key("ctrl+l", "clear", "clear"),
    Key("ctrl+r", "replay", "replay"),
    Key("ctrl+p", "switch_provider", "provider"),
    Key(
        "ctrl+s",
        "toggle_mic",
        "mic",
        alias="f3",
        collision="Ctrl+S works here, but a multiplexer can eat it as XOFF; use F3",
    ),
    Key("ctrl+t", "toggle_transcript", "transcript"),
    Key("tab", "focus_next", "pane"),
)

# Surfaced in the footer and in `--help`, so an unreachable key is never
# advertised as if it worked.
COLLISIONS = tuple(key for key in KEYS if key.collision)


def bindings() -> list[tuple[str, str, str]]:
    """Textual ``BINDINGS`` triples, one per key including aliases."""
    return [(k, key.action, key.description) for key in KEYS for k in key.keys]


def footer() -> str:
    """The hint line at the bottom of the screen."""
    return "   ".join(f"{key.label} {key.description}" for key in KEYS)


__all__ = ["COLLISIONS", "KEYS", "Key", "bindings", "footer"]
