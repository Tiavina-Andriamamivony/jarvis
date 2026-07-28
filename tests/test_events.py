"""Event bus behaviour under the failure modes it exists to survive."""

from __future__ import annotations

import asyncio

import pytest

from jarvis.core.events import (
    AudioLevel,
    Event,
    EventBus,
    ProviderOutput,
    SessionStart,
    VoiceText,
)


async def test_delivers_only_subscribed_types() -> None:
    seen: list[Event] = []

    async with EventBus() as bus:
        bus.subscribe(VoiceText, handler=lambda e: _record(seen, e))
        bus.publish(VoiceText(text="hello", is_final=True))
        bus.publish(ProviderOutput(provider_id="claude", text="ignored"))
        await bus.drain()

    assert len(seen) == 1
    assert isinstance(seen[0], VoiceText)


async def test_no_types_means_everything() -> None:
    seen: list[Event] = []

    async with EventBus() as bus:
        bus.subscribe(handler=lambda e: _record(seen, e))
        bus.publish(SessionStart(provider_id="gemini", cwd="/tmp"))
        bus.publish(AudioLevel(rms=0.5))
        await bus.drain()

    assert len(seen) == 2


async def test_slow_subscriber_does_not_block_a_fast_one() -> None:
    """The failure this design exists to prevent: a slow plugin freezing the UI."""
    gate = asyncio.Event()
    fast: list[Event] = []

    async def slow(_: Event) -> None:
        await gate.wait()

    async with EventBus() as bus:
        # The slow subscriber's queue is deliberately tiny so it saturates
        # immediately; the fast one has room for everything published.
        slow_sub = bus.subscribe(handler=slow, name="slow", queue_size=4)
        bus.subscribe(handler=lambda e: _record(fast, e), name="fast", queue_size=64)

        for i in range(20):
            bus.publish(ProviderOutput(provider_id="claude", text=str(i)))

        # The fast subscriber drains fully while the slow one is still stuck.
        await asyncio.wait_for(_until(lambda: len(fast) == 20), timeout=2)
        assert slow_sub.dropped > 0, "the slow subscriber should absorb its own backpressure"
        gate.set()

    assert len(fast) == 20


async def test_subscriber_exception_is_isolated() -> None:
    """A third-party plugin raising must not kill the session."""
    survivor: list[Event] = []

    async def boom(_: Event) -> None:
        raise RuntimeError("plugin is broken")

    async with EventBus() as bus:
        failing = bus.subscribe(handler=boom, name="boom")
        bus.subscribe(handler=lambda e: _record(survivor, e), name="ok")

        bus.publish(AudioLevel(rms=0.1))
        bus.publish(AudioLevel(rms=0.2))
        await bus.drain()

        assert failing.failures == 2

    assert len(survivor) == 2


async def test_full_queue_drops_and_counts() -> None:
    gate = asyncio.Event()

    async def blocked(_: Event) -> None:
        await gate.wait()

    async with EventBus(queue_size=2) as bus:
        sub = bus.subscribe(handler=blocked, name="blocked")
        for i in range(30):
            bus.publish(AudioLevel(rms=float(i)))

        assert sub.dropped > 0, "a saturated queue must drop rather than grow"
        assert sub.queue.qsize() <= 2 + 1  # +1 possibly in flight
        gate.set()
        await bus.aclose(drain=False)


async def test_publish_never_blocks_the_producer() -> None:
    """Audio callbacks and provider readers must never await a consumer."""
    async with EventBus(queue_size=1) as bus:
        bus.subscribe(handler=lambda _: asyncio.sleep(10), name="stuck")
        loop = asyncio.get_running_loop()
        start = loop.time()
        for i in range(500):
            bus.publish(AudioLevel(rms=float(i)))
        assert loop.time() - start < 0.5
        await bus.aclose(drain=False)


def test_lossiness_reflects_whether_events_accumulate() -> None:
    # Latest-value-wins events may be dropped; accumulating ones may not.
    assert AudioLevel(rms=0.0).lossy is True
    assert VoiceText(text="partial", is_final=False).lossy is True
    assert VoiceText(text="done", is_final=True).lossy is False
    assert ProviderOutput(provider_id="x", text="delta").lossy is False


async def test_subscribe_after_start_is_live_immediately() -> None:
    seen: list[Event] = []
    async with EventBus() as bus:
        bus.subscribe(handler=lambda e: _record(seen, e))
        bus.publish(AudioLevel(rms=1.0))
        await bus.drain()
    assert len(seen) == 1


async def test_unsubscribe_stops_delivery() -> None:
    seen: list[Event] = []
    async with EventBus() as bus:
        sub = bus.subscribe(handler=lambda e: _record(seen, e))
        bus.publish(AudioLevel(rms=1.0))
        await bus.drain()
        bus.unsubscribe(sub)
        bus.publish(AudioLevel(rms=2.0))
        await asyncio.sleep(0.01)
    assert len(seen) == 1


async def test_aclose_is_idempotent() -> None:
    """Closing twice must not hang.

    Regression: an explicit ``aclose`` inside ``async with`` left ``__aexit__``
    to drain queues whose workers were already cancelled, so ``Queue.join``
    waited for a ``task_done`` that would never come.
    """
    async with EventBus() as bus:
        bus.subscribe(handler=lambda _: asyncio.sleep(0))
        bus.publish(AudioLevel(rms=1.0))
        await asyncio.wait_for(bus.aclose(), timeout=1)
        await asyncio.wait_for(bus.aclose(), timeout=1)


async def test_close_without_start_is_safe() -> None:
    bus = EventBus()
    bus.subscribe(handler=lambda _: asyncio.sleep(0))
    await asyncio.wait_for(bus.aclose(), timeout=1)


def test_events_are_immutable() -> None:
    event = VoiceText(text="frozen", is_final=True)
    with pytest.raises(Exception):  # noqa: B017 - pydantic/dataclass error type varies
        event.text = "mutated"  # type: ignore[misc]


# --------------------------------------------------------------------------- #


async def _record(sink: list[Event], event: Event) -> None:
    sink.append(event)


async def _until(predicate: object) -> None:
    while not predicate():  # type: ignore[operator]
        await asyncio.sleep(0.001)
