"""Tier B base: agents that emit a proprietary JSON event stream.

Shared plumbing only. The two tier B providers here differ in the one thing that
matters most -- their process lifecycle -- so this class deliberately does not
decide it:

* Claude Code keeps stdin open, so a single process serves the whole session.
* ``codex exec`` runs one turn per process; continuity is a ``thread_id`` resume.

Subclasses map their own event vocabulary to internal events via
:meth:`translate`, and choose their lifecycle by implementing :meth:`send_prompt`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from abc import abstractmethod
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from jarvis.core.events import Event, ProviderError, ProviderState
from jarvis.core.executor import Executor, ProcessExited
from jarvis.providers.base import BaseProvider, State
from jarvis.providers.registry import DetectedProvider

logger = logging.getLogger(__name__)


class JsonlProvider(BaseProvider):
    """Reads newline-delimited JSON objects and translates them to events."""

    def __init__(self, detected: DetectedProvider, cwd: Path | None = None) -> None:
        super().__init__(detected, cwd)
        self._reader: asyncio.Task[None] | None = None
        self._executor: Executor | None = None

    # -- to implement ------------------------------------------------------ #

    @abstractmethod
    def translate(self, payload: dict[str, Any]) -> Iterator[Event]:
        """Convert one provider event into zero or more internal events."""

    @abstractmethod
    async def send_prompt(self, text: str) -> None: ...

    # -- shared plumbing --------------------------------------------------- #

    def _build_executor(self, extra_args: list[str] | None = None) -> Executor:
        spec = self._detected.spec
        return Executor(
            [str(self._detected.path), *spec.args, *(extra_args or [])],
            cwd=self._cwd,
        )

    async def _consume(self, executor: Executor) -> None:
        """Read one process's stdout to exhaustion, emitting translated events."""
        try:
            async for line in executor.lines():
                for event in self._parse(line):
                    self._emit(event)
        except asyncio.CancelledError:
            raise
        except ProcessExited as exc:
            self._emit(ProviderError(provider_id=self.id, message=str(exc)))
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("jsonl read loop failed")
            self._emit(ProviderError(provider_id=self.id, message=str(exc)))

    def _parse(self, line: str) -> Iterator[Event]:
        """Decode a line and translate it, tolerating non-JSON output.

        Agents interleave human-readable notices with their event stream (Codex
        prints "Reading additional input from stdin..."), so an undecodable line
        is skipped rather than fatal.
        """
        text = line.strip()
        if not text or text[0] != "{":
            logger.debug("skipping non-JSON line: %.120s", text)
            return
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            logger.debug("skipping malformed JSON: %.120s", text)
            return
        if isinstance(payload, dict):
            yield from self.translate(payload)

    async def _stop_reader(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None

    async def stop(self) -> None:
        await self._stop_reader()
        if self._executor is not None:
            await self._executor.stop()
            self._executor = None
        if self._state is not State.ERROR:
            self._set_state(State.STOPPED)
        self._close_stream()

    async def cancel(self) -> None:
        """Interrupt the turn with SIGINT.

        Tier B has no protocol-level cancel, so this is a signal. Unlike ACP, the
        session may not survive -- that difference is exposed through
        ``Capabilities`` rather than hidden.
        """
        if self._executor is not None:
            self._executor.interrupt()

    def _ready(self) -> None:
        self._set_state(State.READY)
        self._emit(ProviderState(provider_id=self.id, state=State.READY))

    def _working(self) -> None:
        self._set_state(State.WORKING)
        self._emit(ProviderState(provider_id=self.id, state=State.WORKING))
