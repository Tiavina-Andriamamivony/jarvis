"""The permission panel -- the one widget that is a trust boundary.

What these pin is ADR-0007 as behaviour rather than as prose: nothing is ever
answered automatically, a destructive request cannot be allowed by a keypress,
and refusing is always available even when allowing is locked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jarvis.core.config import Config
from jarvis.core.events import (
    CommandSent,
    EventBus,
    PermissionAnswer,
    PermissionRequest,
    SendPending,
)
from jarvis.core.risk import CONFIRM_WORD
from jarvis.providers.registry import SPECS, DetectedProvider, Tier

pytest.importorskip("textual")

from jarvis.ui.tui import JarvisApp


class FakeManager:
    def __init__(self) -> None:
        self.submitted: list[str] = []
        self.voice_error: str | None = None
        self.voice: Any = None
        self.cancelled = False

    async def start(self, *, voice: bool = True) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def submit(self, text: str) -> None:
        self.submitted.append(text)

    def cancel_pending(self) -> bool:
        self.cancelled = True
        return True


def build() -> tuple[JarvisApp, EventBus, list[PermissionAnswer]]:
    bus = EventBus()
    answers: list[PermissionAnswer] = []

    async def record(event: Any) -> None:
        answers.append(event)

    bus.subscribe(PermissionAnswer, handler=record, name="recorder")
    spec = next(s for s in SPECS if s.tier is Tier.ACP)
    app = JarvisApp(
        DetectedProvider(spec=spec, path=Path("/usr/bin/fake")),
        Config(),
        cwd=Path("/tmp"),
        bus=bus,
        manager=FakeManager(),  # type: ignore[arg-type]
    )
    return app, bus, answers


def request(
    *, destructive: bool = False, description: str = "write to src/a.py"
) -> PermissionRequest:
    return PermissionRequest(
        provider_id="fake",
        request_id="9001",
        description=description,
        options=("Allow", "Allow always", "Reject"),
        destructive=destructive,
    )


async def settle(pilot: Any, bus: EventBus) -> None:
    await bus.drain()
    await pilot.pause()
    await pilot.pause()


async def test_a_request_opens_the_panel_without_answering_it() -> None:
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(request())
        await settle(pilot, bus)

        assert app.permission.request is not None
        assert "write to src/a.py" in app.permission.text
        # The whole point: showing it must not decide it.
        assert answers == []


async def test_a_number_key_picks_that_option() -> None:
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(request())
        await settle(pilot, bus)

        await pilot.press("2")
        await settle(pilot, bus)

        assert [a.option for a in answers] == ["Allow always"]
        assert app.permission.request is None


async def test_escape_refuses_and_closes() -> None:
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(request())
        await settle(pilot, bus)

        await pilot.press("escape")
        await settle(pilot, bus)

        assert [a.option for a in answers] == [None]
        assert app.permission.request is None


async def test_a_destructive_request_cannot_be_allowed_by_a_keypress() -> None:
    """ADR-0007: a misheard sentence produces a keypress, never the word."""
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(request(destructive=True, description="rm -rf /tmp/x"))
        await settle(pilot, bus)

        await pilot.press("1")
        await settle(pilot, bus)

        assert answers == []
        assert app.permission.request is not None
        assert "locked" in app.permission.text


async def test_the_distinct_word_unlocks_a_destructive_request() -> None:
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(request(destructive=True, description="git reset --hard"))
        await settle(pilot, bus)

        await pilot.press(*CONFIRM_WORD, "enter")
        await settle(pilot, bus)
        assert answers == []  # unlocking is not answering
        assert "locked" not in app.permission.text
        # The reason is shown, so the confirmation is informed.
        assert "discards uncommitted work" in app.permission.text

        await pilot.press("1")
        await settle(pilot, bus)
        assert [a.option for a in answers] == ["Allow"]


async def test_the_wrong_word_neither_unlocks_nor_answers() -> None:
    """A typo must not become a decision in either direction."""
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(request(destructive=True, description="sudo rm -rf /"))
        await settle(pilot, bus)

        await pilot.press(*"yes", "enter")
        await settle(pilot, bus)

        assert answers == []
        assert app.permission.request is not None
        assert "locked" in app.permission.text


async def test_refusing_is_never_gated() -> None:
    """Allowing is locked behind a word; refusing must stay one keypress away."""
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(request(destructive=True, description="rm -rf /tmp/x"))
        await settle(pilot, bus)

        await pilot.press("escape")
        await settle(pilot, bus)

        assert [a.option for a in answers] == [None]


async def test_an_option_that_does_not_exist_is_ignored() -> None:
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(request())
        await settle(pilot, bus)

        await pilot.press("9")
        await settle(pilot, bus)

        assert answers == []
        assert app.permission.request is not None


async def test_the_panel_is_hidden_until_something_asks() -> None:
    app, bus, _ = build()
    async with app.run_test() as pilot:
        await settle(pilot, bus)
        assert app.permission.request is None
        # A digit with no request on screen must not crash or answer.
        await pilot.press("1")
        await settle(pilot, bus)


# -- the cancel window ------------------------------------------------------- #


async def test_a_pending_sentence_is_shown_before_it_is_sent() -> None:
    """ADR-0007: the transcript is displayed before it reaches the agent."""
    app, bus, _ = build()
    async with app.run_test() as pilot:
        bus.publish(
            SendPending(
                provider_id="fake",
                text="rm -rf /tmp/x",
                timeout_ms=3000,
                destructive=True,
            )
        )
        await settle(pilot, bus)

        assert app.transcript.pending_text == "rm -rf /tmp/x"


async def test_escape_cancels_the_pending_sentence_when_no_panel_is_open() -> None:
    app, bus, _ = build()
    async with app.run_test() as pilot:
        bus.publish(SendPending(provider_id="fake", text="oops", timeout_ms=3000))
        await settle(pilot, bus)

        await pilot.press("escape")
        await settle(pilot, bus)

        assert app._manager.cancelled is True  # type: ignore[union-attr]


async def test_the_panel_wins_escape_over_the_window() -> None:
    """Modal first: if something is asking, Esc is answering it."""
    app, bus, answers = build()
    async with app.run_test() as pilot:
        bus.publish(SendPending(provider_id="fake", text="oops", timeout_ms=3000))
        bus.publish(request())
        await settle(pilot, bus)

        await pilot.press("escape")
        await settle(pilot, bus)

        assert [a.option for a in answers] == [None]
        assert app._manager.cancelled is False  # type: ignore[union-attr]


async def test_sending_clears_the_window_display() -> None:
    app, bus, _ = build()
    async with app.run_test() as pilot:
        bus.publish(SendPending(provider_id="fake", text="go", timeout_ms=3000))
        await settle(pilot, bus)
        assert app.transcript.pending_text == "go"

        bus.publish(CommandSent(provider_id="fake", text="go"))
        await settle(pilot, bus)
        assert app.transcript.pending_text == ""
