"""Typed event bus.

Every subsystem talks through this module and nothing else: the UI never calls a
provider, the voice pipeline never touches the UI, plugins reach neither. See
docs/adr/0005-event-bus.md.

Events are classes rather than strings or dicts, so a mistyped event name is a
type error instead of a silently dead subscription.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import ClassVar, TypeVar

logger = logging.getLogger(__name__)

DEFAULT_QUEUE_SIZE = 512


@dataclass(frozen=True, slots=True)
class Event:
    """Base class for everything on the bus.

    ``lossy`` marks events whose meaning is "latest value wins": dropping one
    under load costs nothing because the next one supersedes it. A vu-meter
    reading is lossy; a text delta is not, because deltas accumulate and a
    missing one corrupts what the user reads.
    """

    lossy: ClassVar[bool] = False


# --------------------------------------------------------------------------- #
# Session lifecycle
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class SessionStart(Event):
    provider_id: str
    cwd: str


@dataclass(frozen=True, slots=True)
class SessionEnd(Event):
    provider_id: str
    reason: str = "user_exit"


# --------------------------------------------------------------------------- #
# Voice input
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class VoiceStart(Event):
    """Speech detected. Also the barge-in signal that stops playback."""


@dataclass(frozen=True, slots=True)
class VoiceStop(Event):
    """Trailing silence reached; the utterance is complete."""

    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class VoiceText(Event):
    text: str
    is_final: bool = False

    @property
    def lossy(self) -> bool:  # type: ignore[override]
        # Partial transcripts are replaced by the next partial, so they may be
        # dropped. The final transcript is what gets sent to the agent.
        return not self.is_final


@dataclass(frozen=True, slots=True)
class AudioLevel(Event):
    """Microphone RMS, ~50 per second. Purely cosmetic, always droppable."""

    rms: float
    lossy: ClassVar[bool] = True


# --------------------------------------------------------------------------- #
# Provider output
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class SendPending(Event):
    """A transcript is about to be sent, and can still be caught.

    The grace period ADR-0007 asks for: the sentence is shown *before* it
    reaches the agent, because a transcript is a model's guess about ambient
    noise and silence already sent it without anyone pressing anything.
    """

    provider_id: str
    text: str
    timeout_ms: int
    destructive: bool = False


@dataclass(frozen=True, slots=True)
class SendCancelled(Event):
    provider_id: str
    text: str
    reason: str = "user"


@dataclass(frozen=True, slots=True)
class CommandSent(Event):
    """A human-confirmed prompt left for the provider (see ADR-0007)."""

    provider_id: str
    text: str


@dataclass(frozen=True, slots=True)
class ProviderOutput(Event):
    """A chunk of agent output. Cumulative, therefore never lossy."""

    provider_id: str
    text: str
    channel: str = "assistant"  # assistant | thought | log


@dataclass(frozen=True, slots=True)
class ProviderState(Event):
    provider_id: str
    state: str  # idle | starting | thinking | working | stopped | error


@dataclass(frozen=True, slots=True)
class ProviderError(Event):
    provider_id: str
    message: str


@dataclass(frozen=True, slots=True)
class ToolCall(Event):
    provider_id: str
    tool: str
    status: str = "pending"  # pending | running | done | failed
    detail: str = ""


@dataclass(frozen=True, slots=True)
class PermissionRequest(Event):
    """A provider is asking to do something. Never auto-answered (ADR-0007)."""

    provider_id: str
    request_id: str
    description: str
    options: tuple[str, ...] = ()
    # Set when the description matches a destructive pattern. The panel then
    # demands a distinct word instead of a keypress, because "yes" is exactly
    # what a passing conversation produces (ADR-0007).
    destructive: bool = False


@dataclass(frozen=True, slots=True)
class PermissionAnswer(Event):
    """The human's decision, travelling back down to the adapter.

    On the bus like everything else: the UI must not reach into a provider to
    answer, or the panel could only ever exist in this one UI (ADR-0005).
    """

    provider_id: str
    request_id: str
    option: str | None  # None declines
    reason: str = "user"


# --------------------------------------------------------------------------- #
# Voice output
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class TtsStart(Event):
    text: str


@dataclass(frozen=True, slots=True)
class TtsEnd(Event):
    interrupted: bool = False


# --------------------------------------------------------------------------- #
# Bus
# --------------------------------------------------------------------------- #

E = TypeVar("E", bound=Event)
Handler = Callable[[Event], Awaitable[None]]


@dataclass
class Subscription:
    """One subscriber, with its own queue and worker task.

    Per-subscriber queues are the whole point: a slow plugin fills its own queue
    and no one else's, so it can never freeze the UI.
    """

    name: str
    types: tuple[type[Event], ...]
    handler: Handler
    queue: asyncio.Queue[Event]
    dropped: int = 0
    failures: int = 0
    _task: asyncio.Task[None] | None = field(default=None, repr=False)

    def wants(self, event: Event) -> bool:
        return isinstance(event, self.types)


class EventBus:
    """In-process async fan-out with bounded per-subscriber queues."""

    def __init__(self, queue_size: int = DEFAULT_QUEUE_SIZE) -> None:
        self._queue_size = queue_size
        self._subs: list[Subscription] = []
        self._running = False

    # -- registration ------------------------------------------------------ #

    def subscribe(
        self,
        *types: type[Event],
        handler: Handler,
        name: str | None = None,
        queue_size: int | None = None,
    ) -> Subscription:
        """Register ``handler`` for ``types``. No types means every event."""
        sub = Subscription(
            name=name or str(getattr(handler, "__qualname__", "anonymous")),
            types=types or (Event,),
            handler=handler,
            queue=asyncio.Queue(maxsize=queue_size or self._queue_size),
        )
        self._subs.append(sub)
        if self._running:
            sub._task = asyncio.create_task(self._run(sub), name=f"bus:{sub.name}")
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        if sub in self._subs:
            self._subs.remove(sub)
        if sub._task is not None:
            sub._task.cancel()
            sub._task = None

    # -- lifecycle --------------------------------------------------------- #

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        for sub in self._subs:
            if sub._task is None:
                sub._task = asyncio.create_task(self._run(sub), name=f"bus:{sub.name}")

    async def aclose(self, *, drain: bool = True) -> None:
        """Stop all workers, optionally letting queued events finish first.

        Idempotent: closing twice is a no-op. Without this, a caller that closes
        explicitly and then leaves an ``async with`` block would reach ``drain``
        on queues whose workers are already cancelled, and ``Queue.join`` would
        wait forever for a ``task_done`` nobody will call.
        """
        if not self._running:
            return
        if drain:
            await self.drain()
        self._running = False
        tasks = [s._task for s in self._subs if s._task is not None]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for sub in self._subs:
            sub._task = None

    async def drain(self) -> None:
        """Wait until every queued event has been handled. Used by tests."""
        for sub in self._subs:
            await sub.queue.join()

    async def __aenter__(self) -> EventBus:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # -- publishing -------------------------------------------------------- #

    def publish(self, event: Event) -> None:
        """Hand ``event`` to every interested subscriber. Never blocks.

        Publishing is synchronous and non-blocking by design: the audio callback
        and the provider reader must not await a slow consumer.

        On a full queue the event is dropped rather than awaited. For lossy
        events that is free. For the rest it is a real loss, counted in
        ``Subscription.dropped`` and logged -- a saturated queue means a
        subscriber is broken or starved, and blocking the producer would only
        spread the damage.
        """
        for sub in self._subs:
            if not sub.wants(event):
                continue
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                sub.dropped += 1
                if not event.lossy:
                    logger.warning(
                        "subscriber %r queue full, dropped %s (total dropped: %d)",
                        sub.name,
                        type(event).__name__,
                        sub.dropped,
                    )

    # -- worker ------------------------------------------------------------ #

    async def _run(self, sub: Subscription) -> None:
        while True:
            event = await sub.queue.get()
            try:
                await sub.handler(event)
            except asyncio.CancelledError:
                sub.queue.task_done()
                raise
            except Exception:
                # A third-party plugin raising must not kill the voice session.
                sub.failures += 1
                logger.exception("subscriber %r failed on %s", sub.name, type(event).__name__)
            sub.queue.task_done()
