"""Microphone state and vu-meter.

The vu-meter is the reason the VAD is local (ADR-0003): a bar that lags by a
network round trip tells you nothing about whether you are being heard.
"""

from __future__ import annotations

from textual.reactive import reactive
from textual.widgets import Static

BARS = 24


class MicStatus(Static):
    """One line of state, one line of meter."""

    level: reactive[float] = reactive(0.0)
    listening: reactive[bool] = reactive(False)
    muted: reactive[bool] = reactive(False)
    armed: reactive[bool] = reactive(True)

    DEFAULT_CSS = """
    MicStatus { height: 3; padding: 0 1; }
    """

    def render(self) -> str:
        return f"{self._state()}\n{meter(self.level)}"

    def _state(self) -> str:
        if not self.armed:
            return "[dim]mic off[/]"
        if self.listening:
            return "[bold cyan]listening[/]" + ("  [yellow]muted[/]" if self.muted else "")
        return "[dim]idle[/]" + ("  [yellow]muted[/]" if self.muted else "")


def meter(rms: float, width: int = BARS) -> str:
    """Render an RMS reading as a bar.

    The x120 scale is empirical: speech at a normal distance sits around 0.1--0.2
    RMS, which fills roughly half the bar and leaves headroom for a shout.
    """
    filled = max(0, min(width, int(rms * 120)))
    return f"[green]{'█' * filled}[/][dim]{'·' * (width - filled)}[/]"
