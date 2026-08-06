"""The provider interface.

One interface, three tier adapters (ADR-0002). The core never imports a concrete
provider: it holds a :class:`Provider` and reads :class:`Capabilities` to decide
what the UI may show.

Adapters translate their native output into the events in ``core.events``, whose
shape follows ACP semantics because that is the richest tier and an open
standard. Tier B and C translate *towards* it, never the reverse.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from enum import StrEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

from jarvis.core.events import Event
from jarvis.providers.registry import Capabilities, DetectedProvider


class State(StrEnum):
    """Lifecycle of a provider session, as reported by :meth:`Provider.status`."""

    IDLE = "idle"
    STARTING = "starting"
    READY = "ready"
    WORKING = "working"
    STOPPED = "stopped"
    ERROR = "error"


class ProviderFailure(Exception):
    """The provider could not be started, or died unexpectedly."""


@runtime_checkable
class Provider(Protocol):
    """What every adapter offers, regardless of how the agent is driven.

    ``stream`` is the only way output leaves a provider: adapters push normalised
    events, so a caller never parses provider-specific text.
    """

    @property
    def id(self) -> str: ...

    @property
    def capabilities(self) -> Capabilities: ...

    def status(self) -> State: ...

    async def start(self) -> None:
        """Launch the agent. Idempotent; raises :class:`ProviderFailure` on failure."""
        ...

    async def stop(self) -> None:
        """Terminate the agent and release resources. Idempotent."""
        ...

    async def send_prompt(self, text: str) -> None:
        """Submit a prompt. Must be called after :meth:`start`."""
        ...

    def stream(self) -> AsyncIterator[Event]:
        """Yield normalised events until the session ends."""
        ...

    async def cancel(self) -> None:
        """Interrupt the current turn, keeping the session alive where possible."""
        ...

    async def answer_permission(self, request_id: str, option: str | None) -> bool:
        """Relay a human decision. ``None`` declines.

        Returns whether a request was actually waiting: a late answer to an
        already-expired request must not look like it took effect.
        """
        ...


class BaseProvider:
    """Shared plumbing: identity, state tracking and an output queue.

    Adapters inherit this and implement the transport. It is a base class rather
    than duplicated code because all three tiers need exactly the same event
    plumbing; nothing here is transport-specific.
    """

    def __init__(self, detected: DetectedProvider, cwd: Path | None = None) -> None:
        self._detected = detected
        self._cwd = cwd or Path.cwd()
        self._state = State.IDLE
        self._events: AsyncQueue = AsyncQueue()

    # -- identity ---------------------------------------------------------- #

    @property
    def id(self) -> str:
        return self._detected.spec.id

    @property
    def name(self) -> str:
        return self._detected.spec.name

    @property
    def capabilities(self) -> Capabilities:
        return self._detected.spec.capabilities

    @property
    def cwd(self) -> Path:
        return self._cwd

    def status(self) -> State:
        return self._state

    # -- output ------------------------------------------------------------ #

    def _emit(self, event: Event) -> None:
        """Publish a normalised event to whoever is consuming :meth:`stream`."""
        self._events.put(event)

    def _set_state(self, state: State) -> None:
        self._state = state

    async def stream(self) -> AsyncIterator[Event]:
        """Yield events until the adapter closes the queue."""
        async for event in self._events:
            yield event

    def _close_stream(self) -> None:
        self._events.close()

    # -- permissions -------------------------------------------------------- #

    async def answer_permission(self, request_id: str, option: str | None) -> bool:
        """No structured permission point on this transport, so nothing to answer.

        Only tier A has one (ADR-0007 calls it the net gain of ACP). Tier B and C
        agents prompt inside their own output, where the answer is just text.
        """
        return False


class AsyncQueue:
    """Unbounded queue with an explicit end-of-stream, iterable with ``async for``.

    ``asyncio.Queue`` has no way to say "no more items", which would leave
    ``stream()`` waiting forever after a provider exits. Sentinel-based closing
    keeps that end condition explicit.

    Unbounded is deliberate here, unlike the event bus: dropping a provider's
    output delta would silently corrupt the transcript the user reads, and the
    producer is bounded by the agent's own output rate.
    """

    def __init__(self) -> None:
        import asyncio

        self._queue: asyncio.Queue[Event | None] = asyncio.Queue()
        self._closed = False

    def put(self, event: Event) -> None:
        if not self._closed:
            self._queue.put_nowait(event)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put_nowait(None)

    def __aiter__(self) -> AsyncQueue:
        return self

    async def __anext__(self) -> Event:
        event = await self._queue.get()
        if event is None:
            raise StopAsyncIteration
        return event
