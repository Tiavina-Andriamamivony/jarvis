"""Session lifecycle: one provider, one voice loop, one bus between them.

The piece that was missing until now. ``jarvis send`` wires a provider to stdout
by hand; the TUI cannot, because a UI must not hold a provider (ADR-0005). So the
manager holds both and neither knows about the other:

    voice ──VoiceText(final)──▶ bus ──▶ manager ──▶ provider.send_prompt()
    provider ──stream()──────▶ manager ──▶ bus ──▶ ui, plugins
                                       └──▶ voice.say()

Everything a UI needs is already on the bus, so the manager can run headless --
which is how it is tested, and how ``jarvis send`` could eventually be rewritten.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from jarvis.core.config import Config
from jarvis.core.events import (
    CommandSent,
    Event,
    EventBus,
    PermissionAnswer,
    ProviderError,
    ProviderOutput,
    ProviderState,
    SendCancelled,
    SendPending,
    SessionEnd,
    SessionStart,
    VoiceText,
)
from jarvis.core.risk import is_destructive
from jarvis.providers import factory
from jarvis.providers.base import Provider, ProviderFailure, State
from jarvis.providers.registry import DetectedProvider

if TYPE_CHECKING:
    from jarvis.voice.session import VoiceSession

logger = logging.getLogger(__name__)

# Forced on a destructive sentence even when the grace period is disabled. Long
# enough to read the line and reach for a key, short enough not to be in the way.
DESTRUCTIVE_WINDOW_MS = 3000


class Manager:
    """Runs one provider session, optionally with the voice loop attached.

    Voice is optional on purpose: no key, no microphone, no PortAudio -- the
    session still drives the agent. Speech is never on the critical path.
    """

    def __init__(
        self,
        detected: DetectedProvider,
        config: Config,
        bus: EventBus,
        *,
        cwd: Path | None = None,
        provider: Provider | None = None,
        voice: VoiceSession | None = None,
    ) -> None:
        self._detected = detected
        self._config = config
        self._bus = bus
        self._cwd = cwd or Path.cwd()
        # Injected in tests; built here otherwise, so callers do not have to know
        # which adapter a tier maps to.
        self._provider = provider or factory.build(detected, self._cwd)
        self._voice = voice
        self._reader: asyncio.Task[None] | None = None
        self._voice_error: str | None = None
        # Set while a turn is in flight, so a second utterance during a turn is
        # queued rather than interleaved into the agent's stdin.
        self._busy = False
        self._pending: str | None = None
        # The sentence inside the cancel window, if one is open. Cancelling this
        # task is the veto, so there is no separate "cancelled" flag to desync.
        self._window: asyncio.Task[None] | None = None

    # -- lifecycle ---------------------------------------------------------- #

    async def start(self, *, voice: bool = True) -> None:
        """Start the provider, then the voice loop if it is wanted and usable.

        Raises:
            ProviderFailure: the agent could not be launched. Voice failures are
                reported on the bus instead, because losing speech must not lose
                the session.
        """
        await self._provider.start()
        self._bus.publish(SessionStart(provider_id=self._provider.id, cwd=str(self._cwd)))
        self._reader = asyncio.create_task(self._read_provider(), name="manager:provider")
        self._bus.subscribe(VoiceText, PermissionAnswer, handler=self._on_event, name="manager")

        if voice:
            await self._start_voice()

    async def _start_voice(self) -> None:
        from jarvis.voice.session import AudioUnavailable, SttError, VoiceSession

        if self._voice is None:
            self._voice = VoiceSession(self._config, self._bus)
        try:
            await self._voice.start()
        except (AudioUnavailable, SttError) as exc:
            # Degrade, do not fail: the agent is already running and typing still
            # works. The UI shows the reason and keeps going.
            self._voice_error = str(exc)
            self._voice = None
            logger.warning("voice unavailable: %s", exc)
            self._bus.publish(
                ProviderOutput(provider_id="jarvis", text=f"[voice off: {exc}]", channel="log")
            )

    async def stop(self, reason: str = "user_exit") -> None:
        # A sentence still inside its window is dropped, never flushed on the way
        # out: quitting is not how you approve something.
        window, self._window = self._window, None
        if window is not None:
            window.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await window
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None
        if self._voice is not None:
            await self._voice.stop()
            self._voice = None
        await self._provider.stop()
        self._bus.publish(SessionEnd(provider_id=self._provider.id, reason=reason))

    async def __aenter__(self) -> Manager:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    # -- input -------------------------------------------------------------- #

    async def _on_event(self, event: Event) -> None:
        """Bus subscriber. Only committed transcripts reach an agent (ADR-0007)."""
        if isinstance(event, VoiceText) and event.is_final:
            await self.submit(event.text)
        elif isinstance(event, PermissionAnswer):
            await self._answer_permission(event)

    async def _answer_permission(self, event: PermissionAnswer) -> None:
        """Relay the human's decision to the adapter that asked.

        The UI publishes rather than calling the provider, so the panel does not
        have to know which tier is running (ADR-0005).
        """
        delivered = await self._provider.answer_permission(event.request_id, event.option)
        if not delivered:
            # Late or duplicate. Said out loud because the panel has closed by
            # now and silence would read as consent.
            self._bus.publish(
                ProviderOutput(
                    provider_id="jarvis",
                    text="[permission answer arrived too late: the request already expired]",
                    channel="log",
                )
            )

    async def submit(self, text: str, *, spoken: bool = True) -> None:
        """Send ``text``, holding it if a turn is in flight or a window is open.

        Two sentences spoken over one answer would otherwise arrive interleaved
        with it. The last one wins: waiting to correct yourself is the normal
        reason to speak again mid-turn.

        Typed text skips the configured grace period, because pressing Enter is
        already the confirmation that period exists to obtain (ADR-0007). It does
        not skip the destructive floor: that one is about what the sentence does,
        not about how it arrived.
        """
        if not text.strip():
            return
        if self._window is not None:
            # Speaking again inside the window is a correction, not a queue: the
            # sentence being replaced must never also reach the agent.
            self.cancel_pending()
        elif self._busy:
            self._pending = text
            return
        if self._window_ms(text, spoken=spoken):
            await self._open_window(text, spoken=spoken)
            return
        await self._send(text)

    def _window_ms(self, text: str, *, spoken: bool) -> int:
        """How long to wait before sending ``text``, 0 for straight through.

        A destructive sentence always gets a window, even when the grace period
        is off and even when it was typed: turning the delay off is a statement
        about typing speed, not consent to have ``rm -rf`` fired by a passing
        conversation or a stray Enter.
        """
        configured = self._config.ui.confirm_timeout_ms if spoken else 0
        if is_destructive(text):
            return max(configured, DESTRUCTIVE_WINDOW_MS)
        return configured

    async def _open_window(self, text: str, *, spoken: bool) -> None:
        delay_ms = self._window_ms(text, spoken=spoken)
        self._bus.publish(
            SendPending(
                provider_id=self._provider.id,
                text=text,
                timeout_ms=delay_ms,
                destructive=is_destructive(text),
            )
        )
        self._window = asyncio.create_task(
            self._wait_then_send(text, delay_ms), name="manager:window"
        )

    async def _wait_then_send(self, text: str, delay_ms: int) -> None:
        """Send once the window closes. Cancelling this task is the veto."""
        try:
            await asyncio.sleep(delay_ms / 1000)
        except asyncio.CancelledError:
            self._bus.publish(SendCancelled(provider_id=self._provider.id, text=text))
            raise
        finally:
            self._window = None
        await self._send(text)
        await self._release_pending()

    def cancel_pending(self) -> bool:
        """Veto the sentence waiting in the window. Returns whether one was."""
        window, self._window = self._window, None
        if window is None:
            return False
        window.cancel()
        return True

    async def _send(self, text: str) -> None:
        self._busy = True
        self._bus.publish(CommandSent(provider_id=self._provider.id, text=text))
        try:
            await self._provider.send_prompt(text)
        except ProviderFailure as exc:
            self._busy = False
            self._bus.publish(ProviderError(provider_id=self._provider.id, message=str(exc)))

    async def cancel(self) -> None:
        """Interrupt the turn in flight, keeping the session alive.

        Vetoes an unsent sentence first: one key means "stop what is happening",
        and what is happening is whichever of the two is true.
        """
        self._pending = None
        if self.cancel_pending():
            return
        await self._provider.cancel()

    # -- output ------------------------------------------------------------- #

    async def _read_provider(self) -> None:
        """Forward the provider's events to the bus, and its prose to the voice."""
        try:
            async for event in self._provider.stream():
                self._bus.publish(event)
                if isinstance(event, ProviderOutput) and event.channel == "assistant":
                    await self._speak(event.text)
                elif isinstance(event, ProviderState):
                    await self._on_state(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - transport-specific
            logger.exception("provider stream failed")
            self._bus.publish(ProviderError(provider_id=self._provider.id, message=str(exc)))

    async def _on_state(self, event: ProviderState) -> None:
        if event.state != State.READY or not self._busy:
            return
        # The turn is over: flush the half sentence still buffered, then release
        # whatever was spoken while the agent was working.
        await self._flush()
        self._busy = False
        await self._release_pending()

    async def _release_pending(self) -> None:
        """Let go of whatever was spoken while the agent or a window held it."""
        if self._busy or self._window is not None:
            return
        held, self._pending = self._pending, None
        if held is not None:
            await self.submit(held)

    async def _speak(self, text: str) -> None:
        if self._voice is not None:
            await self._voice.feed_agent_text(text)

    async def _flush(self) -> None:
        if self._voice is not None:
            await self._voice.flush_agent_text()

    # -- state -------------------------------------------------------------- #

    @property
    def provider(self) -> Provider:
        return self._provider

    @property
    def voice(self) -> VoiceSession | None:
        """The voice loop, or None when it is unavailable -- see :attr:`voice_error`."""
        return self._voice

    @property
    def voice_error(self) -> str | None:
        return self._voice_error

    @property
    def busy(self) -> bool:
        return self._busy


__all__ = ["Manager"]
