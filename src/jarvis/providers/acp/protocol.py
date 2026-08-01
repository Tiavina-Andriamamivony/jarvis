"""JSON-RPC 2.0 framing for ACP.

ACP is newline-delimited JSON-RPC 2.0 over stdio, the same transport as LSP. This
module handles framing and correlation only; the semantics live in ``adapter``.

Deliberately hand-rolled rather than pulled from a dependency: the wire format is
a few lines of json, and the ACP schema is still moving (protocolVersion is
negotiated per connection, and capabilities decide what is legal). Owning the
framing means an unknown field is ignored rather than fatal.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1


class ProtocolError(Exception):
    """The peer sent something unusable, or returned an error response."""


@dataclass(frozen=True, slots=True)
class Request:
    id: int
    method: str
    params: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Notification:
    method: str
    params: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Response:
    id: int
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


Message = Request | Notification | Response


def encode(payload: dict[str, Any]) -> str:
    # separators without spaces: fewer bytes on a hot path, and some agents are
    # strict about trailing whitespace.
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def decode(line: str) -> Message | None:
    """Parse one NDJSON line, or return ``None`` if it is not a JSON-RPC message.

    Agents occasionally print banners or logs on stdout. A non-message line is
    skipped rather than fatal: killing a session over a stray log line would be
    the wrong trade.
    """
    text = line.strip()
    if not text or text[0] != "{":
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        logger.debug("ignoring non-JSON stdout line: %.120s", text)
        return None
    if not isinstance(data, dict):
        return None

    if "method" in data:
        method = str(data["method"])
        params = data.get("params")
        params = params if isinstance(params, dict) else {}
        raw_id = data.get("id")
        if raw_id is None:
            return Notification(method=method, params=params)
        return Request(id=int(raw_id), method=method, params=params)

    if "id" in data and ("result" in data or "error" in data):
        result = data.get("result")
        error = data.get("error")
        return Response(
            id=int(data["id"]),
            result=result if isinstance(result, dict) else None,
            error=error if isinstance(error, dict) else None,
        )

    return None


@dataclass
class Connection:
    """Correlates JSON-RPC requests with their responses.

    Transport-agnostic on purpose: it is handed a coroutine that writes a line,
    so it can be tested without a subprocess.
    """

    write_line: Any  # Callable[[str], Awaitable[None]]
    _next_id: int = 1
    _pending: dict[int, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)

    async def request(self, method: str, params: dict[str, Any] | None = None) -> int:
        """Send a request and return its id; await :meth:`result` for the answer."""
        request_id = self._next_id
        self._next_id += 1
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self.write_line(
            encode(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params or {},
                }
            )
        )
        return request_id

    async def result(self, request_id: int, timeout: float | None = None) -> dict[str, Any]:
        """Await the response for ``request_id``."""
        future = self._pending.get(request_id)
        if future is None:
            raise ProtocolError(f"no pending request with id {request_id}")
        try:
            if timeout is None:
                return await future
            return await asyncio.wait_for(future, timeout)
        finally:
            self._pending.pop(request_id, None)

    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a request and wait for its result."""
        return await self.result(await self.request(method, params), timeout)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        await self.write_line(
            encode({"jsonrpc": "2.0", "method": method, "params": params or {}})
        )

    async def respond(self, request_id: int, result: dict[str, Any]) -> None:
        """Answer a request the agent made of us (fs/*, permissions)."""
        await self.write_line(encode({"jsonrpc": "2.0", "id": request_id, "result": result}))

    async def respond_error(self, request_id: int, code: int, message: str) -> None:
        await self.write_line(
            encode(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": code, "message": message},
                }
            )
        )

    def resolve(self, response: Response) -> None:
        """Deliver a response to whoever is awaiting it."""
        future = self._pending.get(response.id)
        if future is None or future.done():
            return
        if response.ok:
            future.set_result(response.result or {})
        else:
            error = response.error or {}
            future.set_exception(
                ProtocolError(
                    f"{error.get('code', '?')}: {error.get('message', 'unknown error')}"
                )
            )

    def fail_all(self, exc: BaseException) -> None:
        """Abort every pending request; used when the agent dies mid-flight."""
        for future in self._pending.values():
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()
