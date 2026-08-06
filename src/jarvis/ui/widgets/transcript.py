"""What you said: a live partial on top of settled history.

The partial is rewritten in place rather than appended. Appending every partial
would show the same sentence growing a word at a time, five times over.

Below both sits the cancel window (ADR-0007): the sentence that is about to be
sent, with the time left to catch it. It is here rather than in the provider
pane because it is still yours until it is sent.
"""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.timer import Timer
from textual.widgets import Static


class Transcript(VerticalScroll):
    """History above, the sentence being spoken below."""

    DEFAULT_CSS = """
    Transcript { height: 1fr; padding: 0 1; }
    Transcript #partial { color: $text-muted; }
    Transcript #pending { display: none; }
    Transcript #pending.active { display: block; }
    """

    # A countdown that only redraws twice a second: this is a "you have time to
    # react" cue, not a stopwatch, and every tick is a full repaint.
    TICK_S = 0.5

    def compose(self) -> ComposeResult:
        yield Static("", id="history")
        yield Static("", id="partial")
        yield Static("", id="pending")

    def on_mount(self) -> None:
        # Raw text, not markup: `last` feeds Ctrl+R straight back to the agent,
        # and re-parsing rendered markup to recover it would be asking for it.
        self._lines: list[str] = []
        self._pending_text = ""
        self._remaining_ms = 0
        self._destructive = False
        self._timer: Timer | None = None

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
        self.clear_pending()

    # -- the cancel window ---------------------------------------------------- #

    def pending(self, text: str, timeout_ms: int, *, destructive: bool = False) -> None:
        """Show ``text`` as about to be sent, counting down."""
        self._pending_text = text
        self._remaining_ms = timeout_ms
        self._destructive = destructive
        line = self.query_one("#pending", Static)
        line.add_class("active")
        self._draw_pending()

        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_interval(self.TICK_S, self._tick)
        self.scroll_end(animate=False)

    def clear_pending(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self._pending_text = ""
        self._remaining_ms = 0
        self.query_one("#pending", Static).remove_class("active")

    def _tick(self) -> None:
        self._remaining_ms -= int(self.TICK_S * 1000)
        if self._remaining_ms <= 0:
            # The manager owns the deadline; this only stops drawing a countdown
            # that has run out. Two clocks would disagree on which one sent it.
            self.clear_pending()
            return
        self._draw_pending()

    def _draw_pending(self) -> None:
        colour = "#f85149" if self._destructive else "#d29922"
        seconds = max(0, self._remaining_ms) / 1000
        self.query_one("#pending", Static).update(
            f"[{colour}]→ sending in {seconds:.1f}s[/] [dim](esc to cancel)[/]\n"
            f"[{colour}]{self._pending_text}[/]"
        )

    @property
    def pending_text(self) -> str:
        """The sentence inside the window, or "" when none is."""
        return self._pending_text

    @property
    def lines(self) -> list[str]:
        return list(self._lines)

    @property
    def last(self) -> str | None:
        """The last thing said, for ``Ctrl+R``."""
        return self._lines[-1] if self._lines else None
