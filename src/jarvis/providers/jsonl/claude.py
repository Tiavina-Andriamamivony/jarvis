"""Claude Code: bidirectional ``stream-json``.

The richest tier B provider. stdin stays open, so one process serves the whole
session -- the same lifecycle as ACP, with a different vocabulary.

Event shapes below were captured from the installed binary (docs/PROVIDERS.md).
Token-level text lives in ``stream_event -> content_block_delta -> text_delta``;
``--include-partial-messages`` is required to get it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from jarvis.core.events import (
    CommandSent,
    Event,
    ProviderError,
    ProviderOutput,
    ToolCall,
)
from jarvis.core.executor import ProcessExited
from jarvis.providers.base import ProviderFailure, State
from jarvis.providers.jsonl.adapter import JsonlProvider


class ClaudeProvider(JsonlProvider):
    """Drives Claude Code over a persistent bidirectional JSON stream."""

    async def start(self) -> None:
        if self._state in (State.READY, State.WORKING):
            return
        self._set_state(State.STARTING)
        self._executor = self._build_executor()
        try:
            await self._executor.start()
        except ProcessExited as exc:
            self._set_state(State.ERROR)
            self._emit(ProviderError(provider_id=self.id, message=str(exc)))
            raise ProviderFailure(str(exc)) from exc

        import asyncio

        self._reader = asyncio.create_task(
            self._consume(self._executor), name=f"claude:{self.id}"
        )
        self._ready()

    async def send_prompt(self, text: str) -> None:
        """Write a user message; the process stays alive for the next turn."""
        if self._executor is None or not self._executor.is_running():
            raise ProviderFailure("provider not started")

        self._emit(CommandSent(provider_id=self.id, text=text))
        self._working()
        payload = {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        }
        try:
            await self._executor.write_line(json.dumps(payload))
        except ProcessExited as exc:
            self._set_state(State.ERROR)
            self._emit(ProviderError(provider_id=self.id, message=str(exc)))
            raise ProviderFailure(str(exc)) from exc

    def translate(self, payload: dict[str, Any]) -> Iterator[Event]:
        kind = payload.get("type")

        # Real token streaming: the only source of character-by-character text.
        if kind == "stream_event":
            event = payload.get("event")
            if isinstance(event, dict):
                yield from self._translate_stream_event(event)
            return

        if kind == "result":
            # End of turn. is_error distinguishes a refusal from a crash.
            if payload.get("is_error"):
                detail = payload.get("result") or payload.get("error") or "turn failed"
                yield ProviderError(provider_id=self.id, message=str(detail))
            self._ready()
            return

        if kind == "system" and payload.get("subtype") == "init":
            model = payload.get("model")
            if model:
                yield ProviderOutput(
                    provider_id=self.id, text=f"[model {model}]", channel="log"
                )
            return

        if kind == "assistant":
            # Non-partial fallback: emitted when partial messages are disabled, so
            # text still appears rather than silently vanishing.
            message = payload.get("message")
            if isinstance(message, dict):
                yield from self._translate_tool_uses(message)

    def _translate_stream_event(self, event: dict[str, Any]) -> Iterator[Event]:
        etype = event.get("type")

        if etype == "content_block_delta":
            delta = event.get("delta")
            if isinstance(delta, dict) and delta.get("type") == "text_delta":
                text = delta.get("text")
                if isinstance(text, str) and text:
                    yield ProviderOutput(provider_id=self.id, text=text)
            elif isinstance(delta, dict) and delta.get("type") == "thinking_delta":
                thought = delta.get("thinking")
                if isinstance(thought, str) and thought:
                    yield ProviderOutput(provider_id=self.id, text=thought, channel="thought")
            return

        if etype == "content_block_start":
            block = event.get("content_block")
            if isinstance(block, dict) and block.get("type") == "tool_use":
                yield ToolCall(
                    provider_id=self.id,
                    tool=str(block.get("name") or "tool"),
                    status="running",
                )

    def _translate_tool_uses(self, message: dict[str, Any]) -> Iterator[Event]:
        content = message.get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                yield ToolCall(
                    provider_id=self.id,
                    tool=str(block.get("name") or "tool"),
                    status="running",
                )
