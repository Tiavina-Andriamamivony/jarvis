"""Scribe v2 Realtime client, against a real local WebSocket server.

A fake server rather than a mocked socket: the messages below are the shapes the
API reference documents, so these tests pin the protocol rather than our own
assumptions about it. No network, no API key, no audio.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from jarvis.voice.stt import ScribeStt, SttError, Transcript

websockets = pytest.importorskip("websockets")
from websockets.asyncio.server import serve  # noqa: E402


async def fake_server(
    handler: Callable[[Any, dict[str, Any]], AsyncIterator[dict[str, Any]]],
) -> tuple[str, Any, list[dict[str, Any]]]:
    """Start a server that replies to each client message via ``handler``.

    Returns the ws:// URL, the server, and the list that records what the client
    actually sent -- which is how the commit flag gets asserted.
    """
    received: list[dict[str, Any]] = []

    async def serve_one(ws: Any) -> None:
        await ws.send(json.dumps({"message_type": "session_started", "session_id": "s1"}))
        async for raw in ws:
            message = json.loads(raw)
            received.append(message)
            async for reply in handler(ws, message):
                await ws.send(json.dumps(reply))

    server = await serve(serve_one, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return f"ws://127.0.0.1:{port}/v1/speech-to-text/realtime", server, received


def client(url: str, **kwargs: Any) -> ScribeStt:
    from websockets.asyncio.client import connect

    async def connect_without_headers(endpoint: str, **_: Any) -> Any:
        # The local server does not care about xi-api-key; dropping the header
        # keeps the test about the protocol.
        return await connect(endpoint)

    return ScribeStt(key="test-key", url=url, connect=connect_without_headers, **kwargs)


async def echo_partials(ws: Any, message: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    if message.get("commit"):
        yield {"message_type": "committed_transcript", "text": "hello world"}
    else:
        yield {"message_type": "partial_transcript", "text": "hello wor"}


async def test_partials_stream_and_the_commit_is_final() -> None:
    url, server, _ = await fake_server(echo_partials)
    stt = client(url)
    try:
        await stt.connect()
        await stt.send_audio(b"\x01\x00" * 320)
        await stt.commit()

        seen: list[Transcript] = []
        async for item in stt.transcripts():
            seen.append(item)
            if item.final:
                break
    finally:
        await stt.close()
        server.close()

    assert [(t.text, t.final) for t in seen] == [("hello wor", False), ("hello world", True)]


async def test_the_commit_flag_rides_on_an_audio_chunk() -> None:
    """The protocol has no separate commit message; it is a flag on the chunk."""
    url, server, received = await fake_server(echo_partials)
    stt = client(url)
    try:
        await stt.connect()
        await stt.send_audio(b"\x02\x00" * 320)
        await stt.commit()
        await asyncio.sleep(0.05)
    finally:
        await stt.close()
        server.close()

    assert [m["message_type"] for m in received] == ["input_audio_chunk"] * 2
    assert [m["commit"] for m in received] == [False, True]
    assert base64.b64decode(received[0]["audio_base_64"]) == b"\x02\x00" * 320
    assert received[0]["sample_rate"] == 16_000


async def test_manual_commit_strategy_is_requested() -> None:
    """Two VADs disagreeing would send half-sentences; ours is the authority."""
    stt = ScribeStt(key="k", language="fr")
    assert "commit_strategy=manual" in stt.endpoint
    assert "audio_format=pcm_16000" in stt.endpoint
    assert "language_code=fr" in stt.endpoint


async def test_auth_failure_is_terminal_not_retried() -> None:
    async def refuse(ws: Any, message: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        yield {"message_type": "auth_error", "error": "invalid api key"}

    url, server, _ = await fake_server(refuse)
    stt = client(url)
    try:
        await stt.connect()
        await stt.send_audio(b"\x00\x00" * 320)
        with pytest.raises(SttError, match="auth_error"):
            async for _ in stt.transcripts():
                pass
    finally:
        await stt.close()
        server.close()


async def test_a_recoverable_error_does_not_end_the_session() -> None:
    async def throttle_then_answer(
        ws: Any, message: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        yield {"message_type": "commit_throttled", "error": "slow down"}
        yield {"message_type": "committed_transcript", "text": "still here"}

    url, server, _ = await fake_server(throttle_then_answer)
    stt = client(url)
    try:
        await stt.connect()
        await stt.commit()
        async for item in stt.transcripts():
            assert item.text == "still here"
            break
    finally:
        await stt.close()
        server.close()


async def test_missing_api_key_is_a_clear_error() -> None:
    stt = ScribeStt(key=None)
    with pytest.raises(SttError, match="ELEVENLABS_API_KEY"):
        await stt.connect()


async def test_junk_frames_are_ignored() -> None:
    """A proxy or a banner must not take down transcription."""

    async def junk_then_text(ws: Any, message: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        await ws.send("not json at all")
        yield {"message_type": "committed_transcript", "text": "survived"}

    url, server, _ = await fake_server(junk_then_text)
    stt = client(url)
    try:
        await stt.connect()
        await stt.commit()
        async for item in stt.transcripts():
            assert item.text == "survived"
            break
    finally:
        await stt.close()
        server.close()
