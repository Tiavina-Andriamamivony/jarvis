"""The agent's side of the screen: prose, tool calls, logs, errors.

Deltas arrive token by token, so the last paragraph is rewritten in place rather
than appended -- appending would print the answer once per token. Anything that
is not prose (a tool call, an error) closes the paragraph and starts a new one,
which is what keeps the interleaving readable.

Tier C output is raw ANSI. It goes through ``Text.from_ansi`` rather than into
the markup parser, which would eat the escape sequences and corrupt the screen
(ADR-0004).
"""

from __future__ import annotations

from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import Static


class ProviderOut(VerticalScroll):
    """Streamed agent output with the non-prose events folded in."""

    DEFAULT_CSS = """
    ProviderOut { height: 1fr; padding: 0 1; }
    """

    def on_mount(self) -> None:
        # The plain text is kept alongside the widgets rather than read back off
        # them: a Textual widget is a rendering target, not a document model, and
        # what it exposes has changed across versions.
        self._blocks: list[str] = []
        self._streaming: Static | None = None
        # The accumulated Text, kept whole so ANSI styling from tier C survives
        # every later delta instead of being flattened and re-wrapped.
        self._pending = Text()

    # -- prose --------------------------------------------------------------- #

    def delta(self, text: str, *, ansi: bool = False) -> None:
        """Append a chunk to the paragraph in flight, starting one if needed."""
        self._pending = self._pending + (Text.from_ansi(text) if ansi else Text(text))
        if self._streaming is None:
            self._streaming = self._append(self._pending)
        else:
            self._blocks[-1] = self._pending.plain
            self._streaming.update(self._pending)
            self.scroll_end(animate=False)

    def end_turn(self) -> None:
        """Close the paragraph so the next delta starts a fresh one."""
        self._streaming = None
        self._pending = Text()

    # -- everything else ------------------------------------------------------ #

    def thought(self, text: str) -> None:
        self.end_turn()
        self._append(Text(text, style="dim italic"))

    def tool(self, name: str, status: str, detail: str = "") -> None:
        self.end_turn()
        mark = {"done": "✓", "failed": "✗", "running": "⏺"}.get(status, "·")
        line = Text(f"{mark} {name}", style="cyan")
        if detail:
            line.append(f"  {detail}", style="dim")
        self._append(line)

    def note(self, text: str) -> None:
        """A log line from the provider or from Jarvis itself.

        Not ``log``: every Textual widget already has one, and shadowing it would
        break the framework's own logging in a way nothing here would notice.
        """
        self.end_turn()
        self._append(Text(text, style="dim"))

    def error(self, text: str) -> None:
        self.end_turn()
        self._append(Text(text, style="bold red"))

    def clear_all(self) -> None:
        self.remove_children()
        self._blocks = []
        self.end_turn()

    # -- internals ------------------------------------------------------------ #

    def _append(self, renderable: Text) -> Static:
        block = Static(renderable)
        self._blocks.append(renderable.plain)
        self.mount(block)
        self.scroll_end(animate=False)
        return block

    @property
    def text(self) -> str:
        """Everything on screen, flattened."""
        return "\n".join(self._blocks)
