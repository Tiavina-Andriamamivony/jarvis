"""Streaming synthesis: sentence chunking, protocol, and the barge-in cut.

The chunking is pure and tested on its own. The protocol runs against a local
WebSocket server speaking the documented message shapes. Playback is a recording
stub -- what matters is that a cut stops it, not that PortAudio works.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest

from jarvis.voice.tts import (
    ElevenTts,
    SentenceBuffer,
    TtsError,
    is_terminal_failure,
    sentences,
)

websockets = pytest.importorskip("websockets")
from websockets.asyncio.server import serve  # noqa: E402

# --------------------------------------------------------------------------- #
# Failure taxonomy
# --------------------------------------------------------------------------- #


def test_a_plan_problem_is_terminal_and_a_network_blip_is_not() -> None:
    assert is_terminal_failure("Free users cannot use library voices via the API.")
    assert is_terminal_failure("Invalid API key")
    assert not is_terminal_failure("websocket: connection reset by peer")
    assert not is_terminal_failure("socket timeout")


# --------------------------------------------------------------------------- #
# Chunking
# --------------------------------------------------------------------------- #


def test_sentences_split_on_terminators() -> None:
    text = "Done. Next up: the tests! Ready?"
    assert list(sentences(text, flush=True)) == ["Done.", "Next up:", "the tests!", "Ready?"]


def test_a_stream_releases_only_complete_sentences() -> None:
    """Prosody needs whole units; half a sentence would be spoken as a fragment."""
    buffer = SentenceBuffer()
    assert list(buffer.feed("I ran the ")) == []
    assert list(buffer.feed("tests. They ")) == ["I ran the tests."]
    assert list(buffer.feed("pass.")) == []
    assert list(buffer.flush()) == ["They pass."]


def test_a_long_clause_is_released_before_it_gets_unbearable() -> None:
    """Dictation without punctuation must not stay silent forever."""
    buffer = SentenceBuffer(max_pending=40)
    released = list(buffer.feed("word " * 20))
    assert released
    assert all(chunk.strip() for chunk in released)
    # Words are never cut in half.
    assert all(part == "word" for chunk in released for part in chunk.split())


def test_nothing_is_released_for_whitespace() -> None:
    buffer = SentenceBuffer()
    assert list(buffer.feed("   \n  ")) == []
    assert list(buffer.flush()) == []


# --------------------------------------------------------------------------- #
# Protocol
# --------------------------------------------------------------------------- #


async def fake_server() -> tuple[str, Any, list[dict[str, Any]]]:
    received: list[dict[str, Any]] = []

    async def serve_one(ws: Any) -> None:
        async for raw in ws:
            message = json.loads(raw)
            received.append(message)
            if message.get("text") == "":
                await ws.send(json.dumps({"isFinal": True}))
                return
            if message.get("text", "").strip():
                audio = base64.b64encode(b"\x01\x00" * 8).decode()
                await ws.send(json.dumps({"audio": audio}))

    server = await serve(serve_one, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return f"ws://127.0.0.1:{port}", server, received


async def counted_server() -> tuple[str, Any, list[dict[str, Any]], list[Any]]:
    """A fake server that records how many connections it accepted."""
    received: list[dict[str, Any]] = []
    connections: list[Any] = []

    async def serve_one(ws: Any) -> None:
        connections.append(ws)
        async for raw in ws:
            message = json.loads(raw)
            received.append(message)
            if message.get("text") == "":
                await ws.send(json.dumps({"isFinal": True}))
                return
            if message.get("text", "").strip():
                audio = base64.b64encode(b"\x01\x00" * 8).decode()
                await ws.send(json.dumps({"audio": audio}))

    server = await serve(serve_one, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return f"ws://127.0.0.1:{port}", server, received, connections


def client(url: str, **kwargs: Any) -> ElevenTts:
    from websockets.asyncio.client import connect

    async def connect_without_headers(endpoint: str, **_: Any) -> Any:
        return await connect(endpoint)

    return ElevenTts(key="test-key", url=url, connect=connect_without_headers, **kwargs)


async def test_text_is_sent_sentence_by_sentence_and_audio_comes_back() -> None:
    url, server, received = await fake_server()
    tts = client(url)
    try:
        chunks = [chunk async for chunk in tts.stream("First one. Second one.")]
    finally:
        server.close()

    assert chunks == [b"\x01\x00" * 8] * 2
    # Opening space, two sentences, then the empty string that ends the stream.
    assert [m["text"] for m in received] == [" ", "First one. ", "Second one. ", ""]


async def test_no_api_key_is_reported_not_hidden() -> None:
    tts = ElevenTts(key=None)
    assert tts.enabled is False
    with pytest.raises(TtsError, match="ELEVENLABS_API_KEY"):
        await tts.speak("hello")


async def test_prewarm_reuses_the_socket_for_the_next_sentence() -> None:
    """The connect round trip must not sit on the critical path of the first
    words: it starts when the first token arrives, and the sentence inherits it."""
    url, server, received, connections = await counted_server()
    tts = client(url)
    try:
        tts.prewarm()
        await asyncio.sleep(0.1)  # let the connect finish
        assert len(connections) == 1
        chunks = [chunk async for chunk in tts.stream("Hello there.")]
        assert chunks == [b"\x01\x00" * 8]
        assert len(connections) == 1  # the sentence reused the prewarmed socket
        # Opening space, then the sentence -- nothing was sent twice.
        assert [m["text"] for m in received] == [" ", "Hello there. ", ""]
    finally:
        await tts.close()
        server.close()


async def test_a_failed_prewarm_falls_back_to_a_fresh_connection() -> None:
    """A prewarm that failed must cost nothing: the sentence connects itself."""
    url, server, _ = await fake_server()
    attempts = 0

    async def flaky(endpoint: str, **_: Any) -> Any:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("no route to host")
        from websockets.asyncio.client import connect

        return await connect(endpoint)

    tts = ElevenTts(key="k", url=url, connect=flaky)
    try:
        tts.prewarm()
        await asyncio.sleep(0.1)
        chunks = [chunk async for chunk in tts.stream("Hello.")]
        assert chunks == [b"\x01\x00" * 8]
        assert attempts == 2
    finally:
        await tts.close()
        server.close()


async def test_endpoint_requests_pcm_so_a_cut_needs_no_decoder() -> None:
    tts = ElevenTts(key="k", voice="Rachel")
    endpoint = tts.endpoint()
    assert "/Rachel/stream-input?" in endpoint
    assert "output_format=pcm_16000" in endpoint


# --------------------------------------------------------------------------- #
# Barge-in
# --------------------------------------------------------------------------- #


class RecordingPlayer:
    """Stands in for the PCM output stream."""

    def __init__(self, delay: float = 0.0) -> None:
        self.written: list[bytes] = []
        self.stopped = False
        self._delay = delay

    def write(self, pcm: bytes) -> None:
        if self._delay:
            import time

            time.sleep(self._delay)
        self.written.append(pcm)

    def stop(self) -> None:
        self.stopped = True


async def test_speaking_plays_the_audio() -> None:
    url, server, _ = await fake_server()
    player = RecordingPlayer()
    tts = client(url, player=player)
    try:
        await tts.speak("Hello there.")
        await asyncio.sleep(0.2)
    finally:
        await tts.close()
        server.close()

    assert player.written == [b"\x01\x00" * 8]


async def test_barge_in_stops_playback() -> None:
    """VoiceStart must silence the speaker before the next word plays."""
    url, server, _ = await fake_server()
    player = RecordingPlayer(delay=0.05)
    tts = client(url, player=player)
    try:
        await tts.speak("One. Two. Three. Four.")
        await asyncio.sleep(0.06)
        await tts.stop()
        # A write already handed to the worker thread runs to completion, exactly
        # as a real device finishes the buffer it holds. One more is the ceiling.
        spoken_at_cut = len(player.written)
        await asyncio.sleep(0.3)
    finally:
        await tts.close()
        server.close()

    assert player.stopped is True
    assert len(player.written) <= spoken_at_cut + 1
    # The remaining sentences were never spoken.
    assert len(player.written) < 4


async def test_a_new_utterance_replaces_the_previous_one() -> None:
    url, server, _ = await fake_server()
    player = RecordingPlayer(delay=0.05)
    tts = client(url, player=player)
    try:
        await tts.speak("One. Two. Three.")
        await asyncio.sleep(0.02)
        await tts.speak("Actually, this instead.")
        await asyncio.sleep(0.3)
    finally:
        await tts.close()
        server.close()

    assert player.stopped is True


async def test_a_synthesis_failure_never_raises_into_the_session() -> None:
    """The text is already on screen; losing the voice must cost nothing else."""

    async def refuse(endpoint: str, **_: Any) -> Any:
        raise OSError("no route to host")

    tts = ElevenTts(key="k", connect=refuse, player=RecordingPlayer())
    await tts.speak("Hello.")
    await asyncio.sleep(0.05)
    await tts.close()  # no exception
