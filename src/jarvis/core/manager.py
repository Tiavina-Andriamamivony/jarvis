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
    SessionEnd,
    SessionStart,
    VoiceText,
)
from jarvis.providers import factory
from jarvis.providers.base import Provider, ProviderFailure, State
from jarvis.providers.registry import DetectedProvider

if TYPE_CHECKING:
    from jarvis.voice.session import VoiceSession

logger = logging.getLogger(__name__)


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

    async def submit(self, text: str) -> None:
        """Send ``text`` to the agent, or hold it until the current turn ends.

        Two sentences spoken over one answer would otherwise arrive interleaved
        with it. The last one wins: waiting to correct yourself is the normal
        reason to speak again mid-turn.
        """
        if not text.strip():
            return
        if self._busy:
            self._pending = text
            return
        self._busy = True
        self._bus.publish(CommandSent(provider_id=self._provider.id, text=text))
        try:
            await self._provider.send_prompt(text)
        except ProviderFailure as exc:
            self._busy = False
            self._bus.publish(ProviderError(provider_id=self._provider.id, message=str(exc)))

    async def cancel(self) -> None:
        """Interrupt the turn in flight, keeping the session alive."""
        self._pending = None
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
