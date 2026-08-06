"""The HUD, through Textual's test pilot -- no TTY, no provider, no microphone.

The manager is faked, so what these tests pin is the UI's own contract: bus
events land in the right pane, a partial is rewritten rather than appended, and a
shortcut calls the manager instead of touching a provider.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jarvis.core.config import Config
from jarvis.core.events import (
    AudioLevel,
    EventBus,
    PermissionRequest,
    ProviderError,
    ProviderOutput,
    ProviderState,
    ToolCall,
    VoiceStart,
    VoiceText,
)
from jarvis.providers.registry import SPECS, DetectedProvider, Tier

pytest.importorskip("textual")

from jarvis.ui.tui import JarvisApp


class FakeVoice:
    def __init__(self) -> None:
        self.muted = False
        self.armed = True
        self.stopped = False

    async def toggle_mute(self) -> bool:
        self.muted = not self.muted
        return self.muted

    async def toggle_armed(self) -> bool:
        self.armed = not self.armed
        return self.armed

    async def stop(self) -> None:
        self.stopped = True


class FakeManager:
    """Records what the UI asks for, and never starts anything."""

    def __init__(self, *, voice_error: str | None = None) -> None:
        self.submitted: list[str] = []
        self.started = False
        self.stopped = False
        self.voice_error = voice_error
        self.voice: Any = None if voice_error else FakeVoice()

    async def start(self, *, voice: bool = True) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def submit(self, text: str) -> None:
        self.submitted.append(text)


def detected(tier: Tier = Tier.ACP) -> DetectedProvider:
    spec = next(s for s in SPECS if s.tier is tier)
    return DetectedProvider(spec=spec, path=Path("/usr/bin/fake"))


def build(**kwargs: Any) -> tuple[JarvisApp, FakeManager, EventBus]:
    bus = EventBus()
    manager = FakeManager(**kwargs)
    app = JarvisApp(
        detected(),
        Config(),
        cwd=Path("/tmp"),
        bus=bus,
        manager=manager,  # type: ignore[arg-type]
    )
    return app, manager, bus


async def settle(pilot: Any, bus: EventBus) -> None:
    """Let the bus deliver and the app apply what it scheduled."""
    await bus.drain()
    await pilot.pause()
    await pilot.pause()


async def test_the_two_panes_are_there_and_the_session_starts() -> None:
    app, manager, bus = build()
    async with app.run_test() as pilot:
        await settle(pilot, bus)
        assert manager.started is True
        assert app.query_one("#voice-pane")
        assert app.query_one("#provider-pane")
    assert manager.stopped is True


async def test_agent_prose_lands_in_the_provider_pane() -> None:
    app, _, bus = build()
    async with app.run_test() as pilot:
        bus.publish(ProviderOutput(provider_id="fake", text="I read "))
        bus.publish(ProviderOutput(provider_id="fake", text="the file."))
        await settle(pilot, bus)

        # One paragraph, not one per token.
        assert app.out.text == "I read the file."


async def test_a_tool_call_breaks_the_paragraph() -> None:
    app, _, bus = build()
    async with app.run_test() as pilot:
        bus.publish(ProviderOutput(provider_id="fake", text="looking"))
        bus.publish(ToolCall(provider_id="fake", tool="Read", status="done", detail="a.py"))
        bus.publish(ProviderOutput(provider_id="fake", text="found it"))
        await settle(pilot, bus)

        lines = app.out.text.splitlines()
        assert lines[0] == "looking"
        assert "Read" in lines[1] and "a.py" in lines[1]
        assert lines[2] == "found it"


async def test_a_partial_transcript_is_replaced_not_appended() -> None:
    app, _, bus = build()
    async with app.run_test() as pilot:
        bus.publish(VoiceText(text="crée un", is_final=False))
        bus.publish(VoiceText(text="crée un endpoint", is_final=False))
        await settle(pilot, bus)
        assert app.transcript.lines == []

        bus.publish(VoiceText(text="crée un endpoint", is_final=True))
        await settle(pilot, bus)
        assert app.transcript.lines == ["crée un endpoint"]


async def test_the_vu_meter_follows_the_microphone() -> None:
    app, _, bus = build()
    async with app.run_test() as pilot:
        bus.publish(VoiceStart())
        bus.publish(AudioLevel(rms=0.15))
        await settle(pilot, bus)

        assert app.mic.listening is True
        assert app.mic.level == pytest.approx(0.15)


async def test_an_error_is_shown_in_the_provider_pane() -> None:
    app, _, bus = build()
    async with app.run_test() as pilot:
        bus.publish(ProviderError(provider_id="fake", message="agent died"))
        await settle(pilot, bus)
        assert "agent died" in app.out.text


async def test_a_permission_request_opens_the_panel_and_is_logged() -> None:
    """ADR-0007: Jarvis does not consent on your behalf.

    What the panel then does with it is pinned in tests/ui/test_permission.py;
    here it is only that the event reaches both surfaces.
    """
    app, _, bus = build()
    async with app.run_test() as pilot:
        bus.publish(
            PermissionRequest(provider_id="fake", request_id="1", description="rm -rf /tmp/x")
        )
        await settle(pilot, bus)
        assert "rm -rf /tmp/x" in app.out.text
        assert app.permission.request is not None


async def test_mute_toggles_the_voice_not_the_widget_alone() -> None:
    app, manager, bus = build()
    async with app.run_test() as pilot:
        await settle(pilot, bus)
        await pilot.press("f2")  # the reliable alias for Ctrl+M
        await pilot.pause()

        assert manager.voice.muted is True
        assert app.mic.muted is True


async def test_the_mic_shortcut_disarms_without_stopping_the_session() -> None:
    app, manager, bus = build()
    async with app.run_test() as pilot:
        await settle(pilot, bus)
        await pilot.press("f3")  # the reliable alias for Ctrl+S
        await pilot.pause()

        assert manager.voice.armed is False
        assert app.mic.armed is False
        assert manager.voice.stopped is False


async def test_clear_empties_both_panes() -> None:
    app, _, bus = build()
    async with app.run_test() as pilot:
        bus.publish(ProviderOutput(provider_id="fake", text="something"))
        bus.publish(VoiceText(text="said this", is_final=True))
        await settle(pilot, bus)

        await pilot.press("ctrl+l")
        await pilot.pause()

        assert app.out.text == ""
        assert app.transcript.lines == []


async def test_replay_resends_the_last_sentence() -> None:
    app, manager, bus = build()
    async with app.run_test() as pilot:
        bus.publish(VoiceText(text="crée un endpoint", is_final=True))
        await settle(pilot, bus)

        await pilot.press("ctrl+r")
        await pilot.pause()

        assert manager.submitted == ["crée un endpoint"]


async def test_replay_with_nothing_said_does_nothing() -> None:
    app, manager, bus = build()
    async with app.run_test() as pilot:
        await settle(pilot, bus)
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert manager.submitted == []


async def test_the_transcript_pane_can_be_hidden() -> None:
    app, _, bus = build()
    async with app.run_test() as pilot:
        await settle(pilot, bus)
        assert app.transcript.display is True
        await pilot.press("ctrl+t")
        await pilot.pause()
        assert app.transcript.display is False


async def test_a_missing_microphone_is_shown_and_the_session_continues() -> None:
    app, _, bus = build(voice_error="no input device")
    async with app.run_test() as pilot:
        await settle(pilot, bus)
        assert "no input device" in app.status
        assert app.mic.armed is False


async def test_the_status_line_follows_the_provider_state() -> None:
    app, _, bus = build()
    async with app.run_test() as pilot:
        bus.publish(ProviderState(provider_id="fake", state="working"))
        await settle(pilot, bus)
        assert "working" in app.status
