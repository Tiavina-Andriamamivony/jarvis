"""Tier A adapter: any agent speaking the Agent Client Protocol.

One implementation drives every ACP agent. On the reference machine that is
Gemini CLI and OpenCode, both verified at ``protocolVersion: 1``; a new ACP agent
needs a descriptor entry and no code (ADR-0002).

Because the internal event model follows ACP semantics, this adapter is mostly a
pass-through -- which is the point of choosing ACP as the normalisation target.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any

from jarvis import __version__
from jarvis.core.events import (
    CommandSent,
    PermissionRequest,
    ProviderError,
    ProviderOutput,
    ProviderState,
    ToolCall,
)
from jarvis.core.executor import Executor, ProcessExited
from jarvis.core.risk import is_destructive
from jarvis.providers.acp.protocol import (
    PROTOCOL_VERSION,
    Connection,
    Notification,
    ProtocolError,
    Request,
    Response,
    decode,
)
from jarvis.providers.base import BaseProvider, ProviderFailure, State
from jarvis.providers.registry import DetectedProvider

logger = logging.getLogger(__name__)

HANDSHAKE_TIMEOUT_S = 60.0

# Long enough to read a diff and think, short enough that an agent is not left
# blocked forever on a user who walked away. Expiring declines.
PERMISSION_TIMEOUT_S = 300.0

# What Jarvis can do for the agent. Only claimed where it is actually implemented:
# over-claiming would make the agent call a method we cannot answer.
CLIENT_CAPABILITIES: dict[str, Any] = {
    "fs": {"readTextFile": True, "writeTextFile": True},
}


class AcpProvider(BaseProvider):
    """Drives an ACP agent over JSON-RPC 2.0 on stdio."""

    def __init__(self, detected: DetectedProvider, cwd: Path | None = None) -> None:
        super().__init__(detected, cwd)
        spec = detected.spec
        self._executor = Executor(
            [str(detected.path), *spec.args],
            cwd=self._cwd,
        )
        self._conn = Connection(write_line=self._executor.write_line)
        self._session_id: str | None = None
        self._reader: asyncio.Task[None] | None = None
        self._agent_info: dict[str, Any] = {}
        self._agent_capabilities: dict[str, Any] = {}
        self._turn: asyncio.Task[None] | None = None
        # One entry per unanswered permission request. Two structures because the
        # task owns the timeout and the future carries the answer in.
        self._pending_permissions: dict[str, asyncio.Task[None]] = {}
        self._permission_answers: dict[str, asyncio.Future[str | None]] = {}

    # -- lifecycle --------------------------------------------------------- #

    async def start(self) -> None:
        """Spawn the agent, negotiate the protocol and open a session."""
        if self._state in (State.READY, State.WORKING):
            return

        self._set_state(State.STARTING)
        self._emit(ProviderState(provider_id=self.id, state=State.STARTING))

        try:
            await self._executor.start()
        except ProcessExited as exc:
            self._fail(f"could not launch {self.name}: {exc}")
            raise ProviderFailure(str(exc)) from exc

        self._reader = asyncio.create_task(self._read_loop(), name=f"acp:{self.id}")

        try:
            await self._handshake()
        except (ProtocolError, ProcessExited, TimeoutError) as exc:
            detail = self._executor.stderr_tail().strip()
            message = f"{self.name} handshake failed: {exc}"
            if detail:
                message = f"{message} ({detail[-400:]})"
            self._fail(message)
            await self.stop()
            raise ProviderFailure(message) from exc

        self._set_state(State.READY)
        self._emit(ProviderState(provider_id=self.id, state=State.READY))

    async def _handshake(self) -> None:
        """``initialize`` then ``session/new``, as the spec requires."""
        result = await self._conn.call(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "clientCapabilities": CLIENT_CAPABILITIES,
                # version is required, not optional: both Gemini CLI and OpenCode
                # reject the handshake with -32602 Invalid params without it.
                "clientInfo": {
                    "name": "jarvis",
                    "title": "Jarvis CLI",
                    "version": __version__,
                },
            },
            timeout=HANDSHAKE_TIMEOUT_S,
        )

        # Never infer compatibility from a version string: use the negotiated
        # protocolVersion and the exchanged capabilities.
        negotiated = result.get("protocolVersion")
        if negotiated != PROTOCOL_VERSION:
            raise ProtocolError(
                f"unsupported protocolVersion {negotiated!r} (jarvis speaks {PROTOCOL_VERSION})"
            )

        self._agent_info = result.get("agentInfo") or {}
        self._agent_capabilities = result.get("agentCapabilities") or {}

        session = await self._conn.call(
            "session/new",
            {"cwd": str(self._cwd), "mcpServers": []},
            timeout=HANDSHAKE_TIMEOUT_S,
        )
        session_id = session.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise ProtocolError("session/new returned no sessionId")
        self._session_id = session_id

    async def stop(self) -> None:
        # Before the connection goes: each one declines on its way out, so the
        # agent gets an answer rather than a dead socket.
        for task in list(self._pending_permissions.values()):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._pending_permissions.clear()

        if self._turn is not None:
            self._turn.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._turn
            self._turn = None

        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None

        await self._executor.stop()
        self._conn.fail_all(ProcessExited(self._executor.returncode, "session stopped"))
        if self._state is not State.ERROR:
            self._set_state(State.STOPPED)
        self._close_stream()

    # -- prompting --------------------------------------------------------- #

    async def send_prompt(self, text: str) -> None:
        """Send a prompt as an ACP ``session/prompt`` request.

        Returns as soon as the turn is under way: output arrives through
        ``session/update`` notifications, so callers keep reading :meth:`stream`.
        """
        if self._session_id is None:
            raise ProviderFailure("provider not started")

        self._emit(CommandSent(provider_id=self.id, text=text))
        self._set_state(State.WORKING)
        self._emit(ProviderState(provider_id=self.id, state=State.WORKING))
        self._turn = asyncio.create_task(self._run_turn(text), name=f"acp:{self.id}:turn")

    async def _run_turn(self, text: str) -> None:
        try:
            result = await self._conn.call(
                "session/prompt",
                {
                    "sessionId": self._session_id,
                    "prompt": [{"type": "text", "text": text}],
                },
            )
            reason = result.get("stopReason", "end_turn")
            if reason not in ("end_turn", "cancelled"):
                self._emit(
                    ProviderOutput(
                        provider_id=self.id,
                        text=f"[turn ended: {reason}]",
                        channel="log",
                    )
                )
        except asyncio.CancelledError:
            raise
        except (ProtocolError, ProcessExited) as exc:
            self._emit(ProviderError(provider_id=self.id, message=str(exc)))
        finally:
            if self._state is State.WORKING:
                self._set_state(State.READY)
                self._emit(ProviderState(provider_id=self.id, state=State.READY))

    async def cancel(self) -> None:
        """Cancel the running turn but keep the session alive.

        ACP has a first-class cancel, so unlike the other tiers this needs no
        signals and the agent stays usable afterwards.
        """
        if self._session_id is None:
            return
        with contextlib.suppress(ProcessExited):
            await self._conn.notify("session/cancel", {"sessionId": self._session_id})

    # -- reading ----------------------------------------------------------- #

    async def _read_loop(self) -> None:
        """Dispatch every incoming message until the agent closes stdout."""
        try:
            async for line in self._executor.lines():
                message = decode(line)
                if message is None:
                    continue
                if isinstance(message, Response):
                    self._conn.resolve(message)
                elif isinstance(message, Notification):
                    self._on_notification(message)
                elif isinstance(message, Request):
                    await self._on_request(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("acp read loop failed")
            self._fail(f"{self.name} connection lost: {exc}")
        else:
            # stdout closed: the agent is gone, so nothing will ever answer.
            self._conn.fail_all(
                ProcessExited(self._executor.returncode, self._executor.stderr_tail())
            )
            if self._state not in (State.STOPPED, State.ERROR):
                self._set_state(State.STOPPED)
                self._emit(ProviderState(provider_id=self.id, state=State.STOPPED))
            self._close_stream()

    def _on_notification(self, message: Notification) -> None:
        if message.method != "session/update":
            return
        update = message.params.get("update")
        if isinstance(update, dict):
            self._on_update(update)

    def _on_update(self, update: dict[str, Any]) -> None:
        """Translate one ``session/update`` into internal events."""
        kind = update.get("sessionUpdate")

        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            text = _content_text(update.get("content"))
            if text:
                channel = "assistant" if kind == "agent_message_chunk" else "thought"
                self._emit(ProviderOutput(provider_id=self.id, text=text, channel=channel))
            return

        if kind in ("tool_call", "tool_call_update"):
            self._emit(
                ToolCall(
                    provider_id=self.id,
                    tool=str(update.get("title") or update.get("kind") or "tool"),
                    status=str(update.get("status") or "pending"),
                    detail=str(update.get("rawInput") or "")[:500],
                )
            )
            return

        if kind == "plan":
            entries = update.get("entries")
            if isinstance(entries, list) and entries:
                summary = "; ".join(
                    str(e.get("content", "")) for e in entries[:5] if isinstance(e, dict)
                )
                self._emit(
                    ProviderOutput(provider_id=self.id, text=f"[plan] {summary}", channel="log")
                )

    async def _on_request(self, message: Request) -> None:
        """Answer a request the agent makes of us."""
        method = message.method

        if method == "session/request_permission":
            # Not awaited: the answer arrives on stdin, and this coroutine is the
            # read loop. Blocking here would deadlock the connection it needs.
            self._pending_permissions[str(message.id)] = asyncio.create_task(
                self._ask_permission(message), name=f"acp:{self.id}:perm"
            )
            return

        if method == "fs/read_text_file":
            await self._read_text_file(message)
            return

        if method == "fs/write_text_file":
            await self._write_text_file(message)
            return

        await self._conn.respond_error(message.id, -32601, f"method not supported: {method}")

    # -- permissions ------------------------------------------------------- #

    async def _ask_permission(self, message: Request) -> None:
        """Surface the request, wait for a human, and relay the answer.

        Never auto-approved: Jarvis is an interface, not an authority (ADR-0007).
        A timeout or a closed session declines, so losing the UI can only ever
        make the outcome safer.
        """
        request_id = str(message.id)
        options = message.params.get("options")
        raw = [o for o in options if isinstance(o, dict)] if isinstance(options, list) else []
        # Keyed by label because that is what the UI shows and answers with; the
        # optionId is what ACP wants back, and only this adapter should know it.
        by_label = {str(o.get("name") or o.get("optionId") or "?"): o for o in raw}

        tool = message.params.get("toolCall")
        description = ""
        if isinstance(tool, dict):
            description = str(tool.get("title") or tool.get("rawInput") or "")
        description = description or "provider requested permission"

        answer: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self._permission_answers[request_id] = answer

        self._emit(
            PermissionRequest(
                provider_id=self.id,
                request_id=request_id,
                description=description,
                options=tuple(by_label),
                destructive=is_destructive(description),
            )
        )

        try:
            chosen = await asyncio.wait_for(answer, PERMISSION_TIMEOUT_S)
        except TimeoutError:
            chosen = None
            self._emit(
                ProviderOutput(
                    provider_id=self.id,
                    text=f"[permission timed out after {PERMISSION_TIMEOUT_S:.0f}s: declined]",
                    channel="log",
                )
            )
        except asyncio.CancelledError:
            # The session is going away. Decline on the way out if the socket is
            # still there, so the agent is not left waiting on a dead client.
            with contextlib.suppress(Exception):
                await self._respond_permission(message.id, None, {})
            raise
        finally:
            self._permission_answers.pop(request_id, None)
            self._pending_permissions.pop(request_id, None)

        await self._respond_permission(message.id, chosen, by_label)

    async def _respond_permission(
        self,
        request_id: int,
        chosen: str | None,
        by_label: dict[str, dict[str, Any]],
    ) -> None:
        option = by_label.get(chosen or "")
        option_id = option.get("optionId") if option else None
        if chosen is None or not isinstance(option_id, str):
            # Unknown label included: answering with a guess would be consenting
            # to something nobody chose.
            outcome: dict[str, Any] = {"outcome": "cancelled"}
        else:
            outcome = {"outcome": "selected", "optionId": option_id}
        with contextlib.suppress(ProcessExited):
            await self._conn.respond(request_id, {"outcome": outcome})

    async def answer_permission(self, request_id: str, option: str | None) -> bool:
        """Deliver a human decision. Returns whether anything was waiting."""
        future = self._permission_answers.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(option)
        return True

    async def _read_text_file(self, message: Request) -> None:
        raw = message.params.get("path")
        if not isinstance(raw, str):
            await self._conn.respond_error(message.id, -32602, "path is required")
            return
        try:
            path = self._safe_path(raw)
            content = await asyncio.to_thread(path.read_text, encoding="utf-8")
        except (OSError, ValueError) as exc:
            await self._conn.respond_error(message.id, -32603, str(exc))
            return
        await self._conn.respond(message.id, {"content": content})

    async def _write_text_file(self, message: Request) -> None:
        raw = message.params.get("path")
        content = message.params.get("content")
        if not isinstance(raw, str) or not isinstance(content, str):
            await self._conn.respond_error(message.id, -32602, "path and content are required")
            return
        try:
            path = self._safe_path(raw)
            path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(path.write_text, content, encoding="utf-8")
        except (OSError, ValueError) as exc:
            await self._conn.respond_error(message.id, -32603, str(exc))
            return
        self._emit(ToolCall(provider_id=self.id, tool="write", status="done", detail=str(path)))
        await self._conn.respond(message.id, {})

    def _safe_path(self, raw: str) -> Path:
        """Resolve ``raw`` and refuse anything outside the session directory.

        The agent already runs with the user's rights, so this is not a sandbox.
        It stops Jarvis from being the *easier* path to a file the agent could not
        otherwise name -- a confused-deputy footgun, cheap to close.
        """
        root = self._cwd.resolve()
        candidate = Path(raw)
        resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
        if resolved != root and root not in resolved.parents:
            raise ValueError(f"path escapes the session directory: {raw}")
        return resolved

    # -- helpers ----------------------------------------------------------- #

    def _fail(self, message: str) -> None:
        self._set_state(State.ERROR)
        self._emit(ProviderError(provider_id=self.id, message=message))
        self._emit(ProviderState(provider_id=self.id, state=State.ERROR))

    @property
    def agent_info(self) -> dict[str, Any]:
        """What the agent reported at ``initialize``. Useful for display."""
        return dict(self._agent_info)

    @property
    def agent_capabilities(self) -> dict[str, Any]:
        return dict(self._agent_capabilities)


def _content_text(content: Any) -> str:
    """Pull text out of an ACP content block, tolerating shape variation."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if isinstance(content.get("text"), str):
            return str(content["text"])
        return ""
    if isinstance(content, list):
        return "".join(_content_text(part) for part in content)
    return ""
