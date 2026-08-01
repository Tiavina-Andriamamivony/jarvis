"""Codex CLI: ``exec --json``, one turn per process.

The structural difference from Claude Code: ``codex exec`` finishes when the turn
finishes. Continuity comes from resuming a ``thread_id``, not from a held-open
stdin, so ``send_prompt`` spawns a fresh process each time.

Verified event shapes (docs/PROVIDERS.md): ``thread.started``, ``turn.started``,
``turn.failed``, ``error``. The failure captured on the reference machine was an
account-authorisation error, and surfacing that clearly is exactly what the UI
needs from this adapter.
"""

from __future__ import annotations

import asyncio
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


class CodexProvider(JsonlProvider):
    """Drives Codex CLI, one process per turn, threaded by ``thread_id``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Carries the conversation across processes; without it every turn would
        # start from an empty context.
        self._thread_id: str | None = None
        # Last error text of the current turn, to suppress Codex's duplicate.
        self._last_error: str | None = None

    async def start(self) -> None:
        """No long-lived process to launch: a turn *is* a process.

        Kept for interface symmetry so the manager treats every tier alike.
        """
        if self._state in (State.READY, State.WORKING):
            return
        self._ready()

    async def send_prompt(self, text: str) -> None:
        if self._state is State.WORKING:
            raise ProviderFailure("a turn is already running")

        self._emit(CommandSent(provider_id=self.id, text=text))
        self._working()
        self._last_error = None  # per turn: the same failure twice still matters

        # Resume the thread when we have one, so context survives across turns.
        extra = ["resume", self._thread_id] if self._thread_id else []
        self._executor = self._build_executor([*extra, text])

        try:
            await self._executor.start()
        except ProcessExited as exc:
            self._set_state(State.ERROR)
            self._emit(ProviderError(provider_id=self.id, message=str(exc)))
            raise ProviderFailure(str(exc)) from exc

        # ``codex exec`` appends stdin to the prompt ("Reading additional input
        # from stdin...") and will not start the turn until it sees EOF. The
        # prompt is already in argv, so close stdin immediately or the turn hangs.
        self._executor.close_stdin()

        self._reader = asyncio.create_task(self._run_turn(), name=f"codex:{self.id}:turn")

    async def _run_turn(self) -> None:
        """Read one process to exhaustion, then return to READY."""
        executor = self._executor
        if executor is None:
            return
        try:
            await self._consume(executor)
        finally:
            if self._state is State.WORKING:
                self._ready()

    def translate(self, payload: dict[str, Any]) -> Iterator[Event]:
        kind = payload.get("type")

        if kind == "thread.started":
            thread_id = payload.get("thread_id")
            if isinstance(thread_id, str):
                self._thread_id = thread_id
            return

        if kind in ("item.completed", "item.updated"):
            item = payload.get("item")
            if isinstance(item, dict):
                yield from self._translate_item(item)
            return

        if kind == "item.delta" or kind == "response.output_text.delta":
            delta = payload.get("delta") or payload.get("text")
            if isinstance(delta, str) and delta:
                yield ProviderOutput(provider_id=self.id, text=delta)
            return

        if kind in ("error", "turn.failed"):
            # Codex reports one failure twice: an ``error`` then a ``turn.failed``
            # repeating it verbatim. Showing it once keeps the transcript honest.
            message = _error_text(payload)
            if message != self._last_error:
                self._last_error = message
                yield ProviderError(provider_id=self.id, message=message)
            return

        if kind == "turn.completed":
            usage = payload.get("usage")
            if isinstance(usage, dict):
                total = usage.get("total_tokens") or usage.get("input_tokens")
                if total:
                    yield ProviderOutput(
                        provider_id=self.id, text=f"[tokens {total}]", channel="log"
                    )

    def _translate_item(self, item: dict[str, Any]) -> Iterator[Event]:
        item_type = item.get("type") or item.get("item_type")

        if item_type in ("assistant_message", "agent_message", "message"):
            text = item.get("text")
            if not isinstance(text, str):
                text = _content_text(item.get("content"))
            if text:
                yield ProviderOutput(provider_id=self.id, text=text)
            return

        if item_type in ("reasoning", "thought"):
            text = item.get("text") or _content_text(item.get("content"))
            if text:
                yield ProviderOutput(provider_id=self.id, text=text, channel="thought")
            return

        if item_type in ("command_execution", "function_call", "tool_call", "file_change"):
            yield ToolCall(
                provider_id=self.id,
                tool=str(item.get("name") or item.get("command") or item_type),
                status=str(item.get("status") or "running"),
                detail=str(item.get("command") or item.get("arguments") or "")[:500],
            )


def _error_text(payload: dict[str, Any]) -> str:
    """Pull a readable message out of Codex's nested error shapes.

    Codex nests a JSON string inside ``error.message``, so the useful detail --
    such as an unsupported-model notice -- needs unwrapping to be legible.
    """
    import json

    raw: Any = payload.get("message")
    if raw is None:
        error = payload.get("error")
        raw = error.get("message") if isinstance(error, dict) else error

    if not isinstance(raw, str):
        return str(raw or "codex reported an error")

    text = raw.strip()
    if text.startswith("{"):
        try:
            nested = json.loads(text)
        except json.JSONDecodeError:
            return text
        if isinstance(nested, dict):
            inner = nested.get("error")
            if isinstance(inner, dict) and isinstance(inner.get("message"), str):
                return str(inner["message"])
            if isinstance(nested.get("message"), str):
                return str(nested["message"])
    return text


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return str(content.get("text") or "")
    if isinstance(content, list):
        return "".join(_content_text(part) for part in content)
    return ""
