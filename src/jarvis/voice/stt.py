"""Speech to text: ElevenLabs Scribe v2 Realtime over a WebSocket.

Commits are **manual**, driven by the local VAD (ADR-0003). Scribe can segment
with its own server-side VAD, but two VADs disagreeing would cut a sentence one
of them still considers open, sending half a prompt to an agent. One authority on
"the sentence is finished", and it is the local one.

Partial transcripts feed the live display; only a committed transcript is ever
handed to a provider.

Protocol (docs/PROVIDERS.md notes the source):

    client -> {"message_type": "input_audio_chunk", "audio_base_64": ...,
               "sample_rate": 16000, "commit": false}
    server -> {"message_type": "partial_transcript",   "text": "hello wor"}
    server -> {"message_type": "committed_transcript", "text": "hello world"}
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode

logger = logging.getLogger(__name__)

DEFAULT_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
API_KEY_ENV = "ELEVENLABS_API_KEY"

# Errors the server reports as a message rather than a close frame. Reconnecting
# on a credentials or quota problem would just hammer the API, so these are
# terminal.
_FATAL = frozenset(
    {
        "auth_error",
        "quota_exceeded",
        "unaccepted_terms",
        "session_time_limit_exceeded",
        "resource_exhausted",
    }
)


class SttError(Exception):
    """The transcription session cannot continue."""


@dataclass(frozen=True, slots=True)
class Transcript:
    """A piece of transcription. ``final`` means committed, so sendable."""

    text: str
    final: bool


class SttEngine(Protocol):
    """What the session needs from a speech-to-text backend.

    A protocol so a local engine (``faster-whisper``) can replace the network one
    without the session layer noticing.
    """

    async def connect(self) -> None: ...
    async def send_audio(self, frame: bytes) -> None: ...
    async def commit(self) -> None: ...
    def transcripts(self) -> AsyncIterator[Transcript]: ...
    async def close(self) -> None: ...


def api_key() -> str | None:
    """The key, from the environment first, then the credentials file.

    Never from config.toml (ADR-0003). The environment wins so an exported key
    overrides whatever ``jarvis setup`` stored, which is what a CI job or a
    per-project shell expects.
    """
    from jarvis.core.credentials import read_key

    return os.environ.get(API_KEY_ENV) or read_key(API_KEY_ENV)


class ScribeStt:
    """Scribe v2 Realtime client with manual commit."""

    def __init__(
        self,
        *,
        key: str | None = None,
        url: str = DEFAULT_URL,
        model: str = "scribe_v2_realtime",
        sample_rate: int = 16_000,
        language: str | None = None,
        connect: Any = None,
    ) -> None:
        self._key = key or api_key()
        self._url = url
        self._model = model
        self._sample_rate = sample_rate
        self._language = language
        # Injected in tests so the protocol can be exercised against a real local
        # WebSocket server rather than a mock of our own assumptions.
        self._connect = connect
        self._ws: Any = None
        self._queue: asyncio.Queue[Transcript | None] = asyncio.Queue()
        self._reader: asyncio.Task[None] | None = None
        self._error: str | None = None

    @property
    def endpoint(self) -> str:
        query = {
            "model_id": self._model,
            "audio_format": f"pcm_{self._sample_rate}",
            # Manual: our VAD owns segmentation, not the server's.
            "commit_strategy": "manual",
        }
        if self._language:
            query["language_code"] = self._language
        return f"{self._url}?{urlencode(query)}"

    async def connect(self) -> None:
        """Open the socket and start reading. Idempotent.

        Raises:
            SttError: no API key, or the connection failed.
        """
        if self._ws is not None:
            return
        if not self._key:
            raise SttError(f"{API_KEY_ENV} is not set; speech recognition is unavailable")

        connect = self._connect
        if connect is None:
            try:
                from websockets.asyncio.client import connect as ws_connect
            except ImportError as exc:
                raise SttError("websockets is not installed; install jarvis[voice]") from exc
            connect = ws_connect

        try:
            self._ws = await connect(
                self.endpoint, additional_headers={"xi-api-key": self._key}
            )
        except Exception as exc:
            raise SttError(f"cannot reach speech recognition: {exc}") from exc

        self._reader = asyncio.create_task(self._read_loop(), name="stt:read")

    async def send_audio(self, frame: bytes, *, commit: bool = False) -> None:
        """Send one PCM frame, optionally ending the segment.

        The commit is a flag on the audio message rather than a message of its
        own, which is what the protocol specifies.
        """
        if self._ws is None:
            raise SttError("not connected")
        payload = {
            "message_type": "input_audio_chunk",
            "audio_base_64": base64.b64encode(frame).decode("ascii"),
            "sample_rate": self._sample_rate,
            "commit": commit,
        }
        try:
            await self._ws.send(json.dumps(payload))
        except Exception as exc:
            raise SttError(f"speech recognition connection lost: {exc}") from exc

    async def commit(self) -> None:
        """End the current segment. An empty chunk carries the flag."""
        await self.send_audio(b"", commit=True)

    async def transcripts(self) -> AsyncIterator[Transcript]:
        """Yield partial and committed transcripts until the socket closes."""
        while True:
            item = await self._queue.get()
            if item is None:
                if self._error:
                    raise SttError(self._error)
                return
            yield item

    async def _read_loop(self) -> None:
        try:
            async for raw in self._ws:
                message = _decode(raw)
                if message is None:
                    continue
                kind = message.get("message_type")

                if kind in ("partial_transcript", "final_transcript"):
                    text = message.get("text")
                    if isinstance(text, str) and text:
                        # A final_transcript still belongs to an open segment: it
                        # is the model's best guess so far, not our commit.
                        self._queue.put_nowait(Transcript(text=text, final=False))
                    continue

                if kind == "committed_transcript":
                    text = message.get("text")
                    if isinstance(text, str) and text.strip():
                        self._queue.put_nowait(Transcript(text=text, final=True))
                    continue

                if kind in _FATAL:
                    self._error = f"{kind}: {message.get('error') or 'no detail'}"
                    break

                if isinstance(kind, str) and kind.endswith(("error", "exceeded", "throttled")):
                    # Recoverable: log it and keep the session alive.
                    logger.warning("stt %s: %s", kind, message.get("error"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._error = str(exc)
        finally:
            self._queue.put_nowait(None)

    async def close(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
            self._ws = None
        self._queue.put_nowait(None)


def _decode(raw: object) -> dict[str, Any] | None:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        return None
    try:
        message = json.loads(raw)
    except json.JSONDecodeError:
        logger.debug("stt: undecodable frame %.120s", raw)
        return None
    return message if isinstance(message, dict) else None
