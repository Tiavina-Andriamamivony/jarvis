"""The permission panel: the one place Jarvis asks instead of relaying.

ADR-0007 makes this the trust boundary. Two rules shape the whole widget:

Jarvis never answers on your behalf, so there is no default option, no timer
that picks one, and no "remember this" -- the adapter's own timeout expires into
a refusal, which is the only automatic outcome that exists.

A destructive action needs a distinct confirmation word rather than a keypress.
The panel therefore has two modes: pick an option, or type ``confirm`` first. A
misheard sentence and a stray Enter both produce a keypress; neither produces
that word.
"""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Input, Static

from jarvis.core.events import PermissionRequest
from jarvis.core.risk import CONFIRM_WORD, confirms, why_destructive


class Permission(Vertical):
    """Shows one request and emits the human's decision as a message."""

    DEFAULT_CSS = """
    Permission { display: none; height: auto; padding: 1; border: round #d29922; }
    Permission.active { display: block; }
    Permission.destructive { border: round #f85149; }
    Permission Input { margin-top: 1; }
    """

    class Decided(Message):
        """Bubbles up to the app, which publishes it on the bus."""

        def __init__(self, request_id: str, option: str | None) -> None:
            super().__init__()
            self.request_id = request_id
            self.option = option

    def compose(self) -> ComposeResult:
        yield Static("", id="perm-body")
        yield Input(placeholder=f"type {CONFIRM_WORD} to allow", id="perm-confirm")

    def on_mount(self) -> None:
        self._request: PermissionRequest | None = None
        self._unlocked = False
        # Mirrored rather than read back off the Static: `renderable` is gone in
        # Textual 8, and a widget is a rendering target, not a document model.
        self._text = ""
        self.query_one("#perm-confirm", Input).display = False

    # -- state --------------------------------------------------------------- #

    @property
    def request(self) -> PermissionRequest | None:
        """The request on screen, or None when the panel is closed."""
        return self._request

    @property
    def options(self) -> tuple[str, ...]:
        return self._request.options if self._request else ()

    def ask(self, request: PermissionRequest) -> None:
        """Open the panel on ``request``, replacing whatever it showed."""
        self._request = request
        self._unlocked = not request.destructive
        self.add_class("active")
        self.set_class(request.destructive, "destructive")

        entry = self.query_one("#perm-confirm", Input)
        entry.display = request.destructive
        entry.value = ""
        self._draw()
        if request.destructive:
            entry.focus()

    def close(self) -> None:
        self._request = None
        self._unlocked = False
        self.remove_class("active")
        self.query_one("#perm-confirm", Input).display = False

    # -- answering ------------------------------------------------------------ #

    def choose(self, index: int) -> bool:
        """Pick option ``index`` (0-based). Returns whether it was accepted.

        Refused while a destructive request is still locked, which is the whole
        point of the lock: the number keys stay inert until the word is typed.
        """
        request = self._request
        if request is None or not self._unlocked or not 0 <= index < len(request.options):
            return False
        self._emit(request.options[index])
        return True

    def decline(self) -> bool:
        """Always available, locked or not: refusing is never gated."""
        if self._request is None:
            return False
        self._emit(None)
        return True

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if self._request is None:
            return
        if confirms(event.value):
            self._unlocked = True
            self.query_one("#perm-confirm", Input).display = False
            self._draw()
        else:
            # Not treated as a refusal: a typo should not answer the question.
            event.input.value = ""
            self._draw(error=f"type {CONFIRM_WORD!r} exactly, or press Esc to refuse")

    def _emit(self, option: str | None) -> None:
        assert self._request is not None
        self.post_message(self.Decided(self._request.request_id, option))
        self.close()

    # -- rendering ------------------------------------------------------------- #

    def _draw(self, error: str = "") -> None:
        request = self._request
        if request is None:
            return

        body = Text()
        body.append("PERMISSION\n", style="bold #d29922")
        body.append(request.description + "\n", style="bold")

        reason = why_destructive(request.description)
        if reason:
            body.append(f"! {reason}\n", style="bold #f85149")

        if self._unlocked:
            for index, label in enumerate(request.options, start=1):
                body.append(f"  [{index}] {label}\n")
            body.append("  [esc] refuse\n", style="dim")
        else:
            body.append(
                f"  locked: type {CONFIRM_WORD} to unlock, or Esc to refuse\n", style="dim"
            )
        if error:
            body.append(error, style="#f85149")

        self._text = body.plain
        self.query_one("#perm-body", Static).update(body)

    @property
    def text(self) -> str:
        """What the panel says."""
        return self._text


__all__ = ["Permission"]
