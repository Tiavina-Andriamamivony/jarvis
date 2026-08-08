"""Text to speech: ElevenLabs streaming synthesis with instant barge-in.

Two things make this more than an HTTP call:

*Sentence chunking.* The provider streams tokens; prosody needs syntactic units.
Text is accumulated and released at sentence boundaries, so the voice sounds like
a sentence rather than a word list.

*Barge-in.* When the user starts speaking, playback stops **now**. That is why
audio goes to ``sounddevice`` rather than an ``mpv`` subprocess: there is no
process to signal and wait on, just a buffer to drop (ADR-0003).

The whole module is optional. No key, no network, ``Ctrl+M``: the session
continues in silence. Speech is never on the critical path to the agent.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator, Iterator
from typing import Any, Protocol
from urllib.parse import urlencode

from jarvis.voice.stt import API_KEY_ENV, api_key
from jarvis.voice.voices import DEFAULT_VOICE

logger = logging.getLogger(__name__)

DEFAULT_URL = "wss://api.elevenlabs.io/v1/text-to-speech"
# PCM out, so playback needs no decoder and a cut is a dropped buffer.
OUTPUT_FORMAT = "pcm_16000"
PLAYBACK_RATE = 16_000

# Sentence end followed by whitespace. Deliberately simple: the cost of a wrong
# split is a slightly odd pause, and a real sentence tokeniser is a dependency
# and a language model's worth of edge cases for that.
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|(?<=[:;])\s+")
# Long clause with no terminator yet -- someone dictating without punctuation
# should not wait for the whole paragraph before hearing anything.
_MAX_PENDING = 160


class TtsError(Exception):
    """Synthesis is unavailable. Never fatal to a session."""


# Reasons retrying will never fix: a plan, a key or a policy problem. Anything
# else -- no route, a reset socket, a timeout -- is transient, and the session
# retries it after a cooldown rather than muting for good.
_TERMINAL = (
    "free users",
    "plan",
    "subscription",
    "quota",
    "exceeded",
    "unauthorized",
    "api_key",
    "api key",
    "authentication",
    "does not exist",
    "not available",
    "not found",
    "websockets is not installed",
)


def is_terminal_failure(reason: str) -> bool:
    """Whether ``reason`` will keep failing however often it is retried."""
    lowered = reason.lower()
    return any(token in lowered for token in _TERMINAL)


class TtsEngine(Protocol):
    """What a session needs from a speech synthesiser."""

    @property
    def speaking(self) -> bool: ...
    async def speak(self, text: str) -> None: ...
    def prewarm(self) -> None: ...
    async def stop(self) -> None: ...
    async def close(self) -> None: ...


def sentences(text: str, *, flush: bool = False) -> Iterator[str]:
    """Split ``text`` into speakable units.

    Yields only complete units unless ``flush``, so a caller can feed a token
    stream directly and get back whole sentences.
    """
    parts = _SENTENCE_END.split(text)
    tail = parts.pop() if parts else ""
    for part in parts:
        if part.strip():
            yield part.strip()
    if flush and tail.strip():
        yield tail.strip()


class SentenceBuffer:
    """Accumulates streamed tokens, releasing whole sentences.

    Separate from the engine so the chunking rule is testable without a socket,
    and so a different engine inherits it for free.
    """

    def __init__(self, max_pending: int = _MAX_PENDING) -> None:
        self._pending = ""
        self._max_pending = max_pending

    def feed(self, chunk: str) -> Iterator[str]:
        self._pending += chunk
        while True:
            match = _SENTENCE_END.search(self._pending)
            if match:
                head, self._pending = (
                    self._pending[: match.start()],
                    self._pending[match.end() :],
                )
                if head.strip():
                    yield head.strip()
                continue
            if len(self._pending) >= self._max_pending:
                # Break at the last space so a word is never cut in half.
                cut = self._pending.rfind(" ", 0, self._max_pending)
                if cut <= 0:
                    return
                head, self._pending = self._pending[:cut], self._pending[cut + 1 :]
                if head.strip():
                    yield head.strip()
                continue
            return

    def flush(self) -> Iterator[str]:
        """Release whatever is left, at end of turn."""
        rest, self._pending = self._pending, ""
        if rest.strip():
            yield rest.strip()


class ElevenTts:
    """Streaming synthesis over a WebSocket, one connection per utterance.

    Per utterance rather than per session because a barge-in must be able to
    abandon everything in flight: closing the socket is the cut, with no
    half-spoken buffer left to reconcile. The connect is the one part that has
    nothing to do with the text, so it may start early -- see :meth:`prewarm`.
    """

    def __init__(
        self,
        *,
        key: str | None = None,
        voice: str = DEFAULT_VOICE,  # an id, never a display name
        model: str = "eleven_flash_v2_5",
        url: str = DEFAULT_URL,
        connect: Any = None,
        player: Any = None,
    ) -> None:
        self._key = key or api_key()
        self._voice = voice
        self._model = model
        self._url = url
        self._connect = connect
        self._player = player
        self._task: asyncio.Task[None] | None = None
        # A socket opened early, ready for the next utterance. Opened by
        # :meth:`prewarm`, consumed -- and closed -- by :meth:`stream`, so a
        # barge-in can still abandon everything in flight by dropping it.
        self._prepared: asyncio.Task[Any] | None = None
        self._ws: Any | None = None
        # Set on stop, cleared on speak. A write already handed to a worker
        # thread cannot be recalled, so cancellation alone would still let one
        # buffer reach the speaker after the cut. This flag closes that window.
        self._stopped = asyncio.Event()
        self._failure: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._key)

    @property
    def failure(self) -> str | None:
        """Why the last utterance produced no sound, if it did not."""
        return self._failure

    @property
    def speaking(self) -> bool:
        """Whether audio is being played right now.

        Derived from the task rather than a flag set alongside it: a flag has to
        be cleared on every exit path, including cancellation, and the one that
        gets missed is the one that leaves the microphone shut for good.
        """
        task = self._task
        return task is not None and not task.done()

    def endpoint(self, voice_id: str | None = None) -> str:
        query = {"model_id": self._model, "output_format": OUTPUT_FORMAT}
        return f"{self._url}/{voice_id or self._voice}/stream-input?{urlencode(query)}"

    async def speak(self, text: str) -> None:
        """Synthesise and play ``text``, replacing anything already speaking."""
        if not text.strip():
            return
        if not self._key:
            raise TtsError(f"{API_KEY_ENV} is not set; speech synthesis is unavailable")
        await self.stop()
        self._stopped.clear()
        self._failure = None
        self._task = asyncio.create_task(self._run(text), name="tts:speak")

    async def wait(self) -> None:
        """Block until the current utterance finishes. Never used by the UI."""
        task = self._task
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def stop(self) -> None:
        """Cut playback immediately. The barge-in path -- must not await I/O."""
        self._stopped.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self._player is not None:
            with contextlib.suppress(Exception):
                self._player.stop()

    async def close(self) -> None:
        await self.stop()
        if self._prepared is not None:
            prepared = self._prepared
            self._prepared = None
            prepared.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await prepared
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()

    def prewarm(self) -> None:
        """Start opening the synthesis socket, so the first sentence is not held up.

        Called when the agent's first token arrives, well before the first
        sentence boundary: the handshake is a round trip that has nothing to do
        with the text. Idempotent, and never fatal -- a failed prewarm is simply
        retried by the sentence it was meant for.
        """
        if self._prepared is not None or self._ws is not None or not self._key:
            return
        self._prepared = asyncio.create_task(self._prepare(), name="tts:prewarm")

    async def _prepare(self) -> None:
        """Open the socket and hold it ready for the next utterance."""
        ws: Any = None
        try:
            ws = await self._open()
        except asyncio.CancelledError:
            if ws is not None:
                with contextlib.suppress(Exception):
                    await ws.close()
            raise
        except Exception:
            # A failed prewarm costs nothing yet: the sentence opens its own
            # connection, and that one reports the real problem.
            return
        self._ws = ws

    async def _run(self, text: str) -> None:
        try:
            async for chunk in self.stream(text):
                await self._play(chunk)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Never raised into the session: the text is on screen already, and
            # losing the voice must not lose the turn. Kept so a caller that
            # cares -- `jarvis say` -- can report it.
            self._failure = _close_reason(exc) if not isinstance(exc, TtsError) else str(exc)
            # debug, not warning: whoever cares reads ``failure`` and reports it
            # once. Logging at warning printed the same sentence twice.
            logger.debug("speech synthesis failed: %s", self._failure)

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        """Yield raw PCM for ``text``, sentence by sentence."""
        ws = await self._acquire()
        try:
            for sentence in sentences(text, flush=True):
                await ws.send(json.dumps({"text": sentence + " "}))
            await ws.send(json.dumps({"text": ""}))  # end of stream

            try:
                async for raw in ws:
                    message = _decode(raw)
                    if message is None:
                        continue
                    audio = message.get("audio")
                    if isinstance(audio, str) and audio:
                        yield base64.b64decode(audio)
                    if message.get("isFinal"):
                        return
            except Exception as exc:
                # ElevenLabs refuses a voice or a plan by closing with a policy
                # frame. Its reason is the useful part; the websockets exception
                # text around it is not.
                raise TtsError(_close_reason(exc)) from exc
        finally:
            with contextlib.suppress(Exception):
                await ws.close()

    async def _acquire(self) -> Any:
        """The socket for one utterance: the prewarmed one, if it is ready.

        If the prewarm is still connecting the sentence arrived early, and it is
        worth waiting for: the connect was already under way, so this is the
        tail of the round trip, not a fresh one.
        """
        if self._prepared is not None:
            prepared, self._prepared = self._prepared, None
            ws = await prepared
            if ws is not None:
                return ws
        ws = self._ws
        self._ws = None
        if ws is not None:
            return ws
        return await self._open()

    async def _open(self) -> Any:
        """Connect and send the protocol's opening message."""
        connect = self._connect
        if connect is None:
            try:
                from websockets.asyncio.client import connect as ws_connect
            except ImportError as exc:
                raise TtsError("websockets is not installed; install jarvis[voice]") from exc
            connect = ws_connect

        ws = await connect(self.endpoint(), additional_headers={"xi-api-key": self._key})
        # The protocol requires an opening message whose text is a single
        # space, then chunks that each end with one.
        await ws.send(json.dumps({"text": " ", "generation_config": {}}))
        return ws

    async def _play(self, pcm: bytes) -> None:
        if self._stopped.is_set():
            return
        if self._player is None:
            self._player = _open_player()
        player = self._player
        await asyncio.to_thread(player.write, pcm)


def _open_player() -> Any:
    """Open a PCM output stream. Raises :class:`TtsError` if audio is missing."""
    try:
        import sounddevice
    except (ImportError, OSError) as exc:
        raise TtsError(f"audio output unavailable ({exc}); install jarvis[voice]") from exc

    # A raw stream takes bytes, so the playback path needs no numpy conversion.
    stream = sounddevice.RawOutputStream(samplerate=PLAYBACK_RATE, channels=1, dtype="int16")
    stream.start()
    return stream


def _close_reason(exc: Exception) -> str:
    """Pull the server's own sentence out of a WebSocket close.

    ``websockets`` renders a close as "received 1008 (policy violation) <reason>;
    then sent 1008 …", which repeats the only part worth reading.
    """
    text = str(exc)
    head = text.split("; then sent")[0]
    _, _, reason = head.partition(")")
    return (reason or head).strip() or "speech synthesis refused the request"


def _decode(raw: object) -> dict[str, Any] | None:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        return None
    try:
        message = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return message if isinstance(message, dict) else None
