"""What you said: a live partial on top of settled history.

The partial is rewritten in place rather than appended. Appending every partial
would show the same sentence growing a word at a time, five times over.
"""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Static


class Transcript(VerticalScroll):
    """History above, the sentence being spoken below."""

    DEFAULT_CSS = """
    Transcript { height: 1fr; padding: 0 1; }
    Transcript #partial { color: $text-muted; }
    """

    def compose(self) -> ComposeResult:
        yield Static("", id="history")
        yield Static("", id="partial")

    def on_mount(self) -> None:
        # Raw text, not markup: `last` feeds Ctrl+R straight back to the agent,
        # and re-parsing rendered markup to recover it would be asking for it.
        self._lines: list[str] = []

    def partial(self, text: str) -> None:
        self.query_one("#partial", Static).update(f"· {text}" if text else "")

    def final(self, text: str) -> None:
        """Settle a sentence into history and clear the live line."""
        self._lines.append(text)
        history = "\n".join(f"[bold]»[/] {line}" for line in self._lines)
        self.query_one("#history", Static).update(history)
        self.partial("")
        self.scroll_end(animate=False)

    def clear_all(self) -> None:
        self._lines = []
        self.query_one("#history", Static).update("")
        self.partial("")

    @property
    def lines(self) -> list[str]:
        return list(self._lines)

    @property
    def last(self) -> str | None:
        """The last thing said, for ``Ctrl+R``."""
        return self._lines[-1] if self._lines else None
