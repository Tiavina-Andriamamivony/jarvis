"""The HUD: voice on the left, provider on the right.

The UI holds no provider and no microphone. It subscribes to the bus and calls
the manager, which is what keeps it replaceable and keeps the core testable
without a terminal (ADR-0004, ADR-0005).

Bus events arrive on the bus's own tasks, not Textual's, so every handler hops
through ``call_from_thread``-equivalent scheduling: ``app.call_later`` posts the
update onto the app's message loop instead of mutating widgets from outside it.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from jarvis.core.config import Config
from jarvis.core.events import (
    AudioLevel,
    CommandSent,
    Event,
    EventBus,
    PermissionAnswer,
    PermissionRequest,
    ProviderError,
    ProviderOutput,
    ProviderState,
    SendCancelled,
    SendPending,
    ToolCall,
    TtsEnd,
    TtsStart,
    VoiceStart,
    VoiceStop,
    VoiceText,
)
from jarvis.core.manager import Manager
from jarvis.providers.registry import DetectedProvider
from jarvis.ui import keys
from jarvis.ui.widgets.mic_status import MicStatus
from jarvis.ui.widgets.permission import Permission
from jarvis.ui.widgets.provider_out import ProviderOut
from jarvis.ui.widgets.transcript import Transcript


class JarvisApp(App[None]):
    """Two columns, one status line, one hint line."""

    CSS_PATH = "theme.tcss"
    # The digits answer the permission panel and carry an argument, so they are
    # not in `keys.py`: that list is triples, and the footer must not advertise
    # keys that do nothing until a request is on screen.
    BINDINGS: ClassVar[list[BindingType]] = [
        *keys.bindings(),
        *(
            Binding(str(n), f"answer_permission({n})", f"option {n}", show=False)
            for n in range(1, 10)
        ),
        Binding("escape", "refuse", "refuse", show=False),
    ]
    # Ctrl+C must quit (spec). Textual binds it to its own palette by default.
    ENABLE_COMMAND_PALETTE = False

    def __init__(
        self,
        detected: DetectedProvider,
        config: Config,
        *,
        cwd: Path | None = None,
        bus: EventBus | None = None,
        manager: Manager | None = None,
        voice: bool = True,
    ) -> None:
        super().__init__()
        self._detected = detected
        self._config = config
        self._bus = bus or EventBus()
        self._cwd = cwd or Path.cwd()
        self._manager = manager
        self._want_voice = voice
        self._state = "starting"
        self._speaking = False
        self.status = ""

    # -- layout --------------------------------------------------------------- #

    def compose(self) -> ComposeResult:
        with Horizontal(id="panes"):
            with Vertical(id="voice-pane", classes="pane"):
                yield Static("VOIX", classes="pane-title")
                yield MicStatus(id="mic")
                yield Transcript(id="transcript")
            with Vertical(id="provider-pane", classes="pane"):
                yield Static(self._detected.name.upper(), classes="pane-title")
                yield Permission(id="permission")
                yield ProviderOut(id="output")
        yield Static("", id="status")
        yield Static(keys.footer(), id="footer")

    # -- lifecycle ------------------------------------------------------------- #

    async def on_mount(self) -> None:
        self._subscribe()
        await self._bus.start()
        if self._manager is None:
            self._manager = Manager(self._detected, self._config, self._bus, cwd=self._cwd)
        try:
            await self._manager.start(voice=self._want_voice)
        except Exception as exc:
            self.out.error(f"{self._detected.name}: {exc}")
            self._set_state("error")
            return
        if self._manager.voice_error:
            self.mic.armed = False
        self._set_state("ready")

    async def on_unmount(self) -> None:
        if self._manager is not None:
            await self._manager.stop()
        await self._bus.aclose(drain=False)

    def _subscribe(self) -> None:
        self._bus.subscribe(handler=self._on_event, name="tui")

    async def _on_event(self, event: Event) -> None:
        """Bus handler. Runs on the bus's task, so it only schedules work."""
        self.call_later(self._apply, event)

    # -- rendering -------------------------------------------------------------- #

    def _apply(self, event: Event) -> None:
        if isinstance(event, AudioLevel):
            self.mic.level = event.rms
        elif isinstance(event, VoiceStart):
            self.mic.listening = True
        elif isinstance(event, VoiceStop):
            self.mic.listening = False
        elif isinstance(event, VoiceText):
            if event.is_final:
                self.transcript.final(event.text)
            else:
                self.transcript.partial(event.text)
        elif isinstance(event, SendPending):
            self.transcript.pending(event.text, event.timeout_ms, destructive=event.destructive)
        elif isinstance(event, SendCancelled):
            self.transcript.clear_pending()
            self.out.note("> not sent")
        elif isinstance(event, CommandSent):
            self.transcript.clear_pending()
        elif isinstance(event, ProviderOutput):
            self._output(event)
        elif isinstance(event, ToolCall):
            self.out.tool(event.tool, event.status, event.detail)
        elif isinstance(event, PermissionRequest):
            # ADR-0007: shown, never answered here. The panel waits for a human,
            # and the adapter's own timeout expires into a refusal.
            self.permission.ask(event)
            self.out.note(f"? permission requested: {event.description}")
        elif isinstance(event, ProviderError):
            self.out.error(event.message)
        elif isinstance(event, ProviderState):
            self._set_state(event.state)
            if event.state == "ready":
                self.out.end_turn()
        elif isinstance(event, TtsStart):
            self._set_state(self._state, speaking=True)
        elif isinstance(event, TtsEnd):
            self._set_state(self._state, speaking=False)

    def _output(self, event: ProviderOutput) -> None:
        if event.channel == "assistant":
            self.out.delta(event.text, ansi=self._detected.spec.tier.value == "C")
        elif event.channel == "thought":
            if self._config.ui.show_transcript:
                self.out.thought(event.text)
        else:
            self.out.note(event.text)

    def _set_state(self, state: str, *, speaking: bool | None = None) -> None:
        self._state = state
        if speaking is not None:
            self._speaking = speaking
        parts = [f"{self._detected.name} · {state}"]
        if self._speaking:
            parts.append("speaking")
        if self._manager is not None and self._manager.voice_error:
            parts.append(f"voice off: {self._manager.voice_error}")
        # Kept as a string too: a widget is a rendering target, not somewhere to
        # read state back from.
        self.status = "  ".join(parts)
        self.query_one("#status", Static).update(self.status)

    # -- widgets ---------------------------------------------------------------- #

    @property
    def mic(self) -> MicStatus:
        return self.query_one("#mic", MicStatus)

    @property
    def transcript(self) -> Transcript:
        return self.query_one("#transcript", Transcript)

    @property
    def out(self) -> ProviderOut:
        return self.query_one("#output", ProviderOut)

    @property
    def permission(self) -> Permission:
        return self.query_one("#permission", Permission)

    # -- the trust boundary --------------------------------------------------- #

    def on_permission_decided(self, event: Permission.Decided) -> None:
        """Publish the decision; the manager routes it to whichever tier asked."""
        self._bus.publish(
            PermissionAnswer(
                provider_id=self._detected.spec.id,
                request_id=event.request_id,
                option=event.option,
            )
        )
        self.out.note(f"> permission {event.option or 'refused'}")

    def action_answer_permission(self, index: int) -> None:
        self.permission.choose(index - 1)

    def action_refuse(self) -> None:
        """Esc: the one "no" key.

        The panel comes first because it is modal -- if something is asking, that
        is what Esc is answering. Otherwise it catches the sentence in flight.
        """
        if self.permission.decline():
            return
        if self._manager is not None:
            self._manager.cancel_pending()

    # -- actions ------------------------------------------------------------------ #

    async def action_toggle_mute(self) -> None:
        voice = self._manager.voice if self._manager else None
        if voice is None:
            return
        self.mic.muted = await voice.toggle_mute()

    async def action_toggle_mic(self) -> None:
        """``Ctrl+S``. Stops sending audio without tearing the session down."""
        voice = self._manager.voice if self._manager else None
        if voice is None:
            return
        self.mic.armed = await voice.toggle_armed()

    def action_clear(self) -> None:
        self.out.clear_all()
        self.transcript.clear_all()

    async def action_replay(self) -> None:
        """``Ctrl+R``. Resend the last thing you said, misheard or not."""
        last = self.transcript.last
        if last and self._manager is not None:
            await self._manager.submit(last)

    def action_toggle_transcript(self) -> None:
        pane = self.query_one("#transcript", Transcript)
        pane.display = not pane.display

    def action_switch_provider(self) -> None:
        # Switching means tearing down one agent and starting another mid-session;
        # it belongs with the permissions work in phase 5, not bolted on here.
        self.out.note("[provider switching arrives in phase 5]")

    async def action_quit(self) -> None:
        self.exit()


def run(
    detected: DetectedProvider,
    config: Config,
    *,
    cwd: Path | None = None,
    voice: bool = True,
) -> None:
    """Blocking entry point used by the CLI."""
    JarvisApp(detected, config, cwd=cwd, voice=voice).run()


__all__ = ["JarvisApp", "run"]
