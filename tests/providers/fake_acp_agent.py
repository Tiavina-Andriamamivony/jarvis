"""A minimal ACP agent, used as a stand-in for a real one in tests.

Mirrors the handshake shape captured from Gemini CLI 0.44.0 and OpenCode 1.18.5
(see docs/PROVIDERS.md), so the adapter is tested against the protocol rather
than against a mock of itself. Behaviour is switched by argv so one script covers
the happy path and the failure modes.

Modes:
    normal        handshake, stream two chunks and a tool call, end the turn
    thought       emit a thought chunk before the message
    permission    ask for permission mid-turn
    readfile      call back into the client with fs/read_text_file
    noise         print a banner and a log line on stdout before the handshake
    bad_version   answer initialize with an unsupported protocolVersion
    no_session    answer session/new without a sessionId
    crash         exit immediately
    hang          accept initialize but never answer
    error         reply to session/prompt with a JSON-RPC error
"""

from __future__ import annotations

import json
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "normal"


def send(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def update(session: str, body: dict[str, object]) -> None:
    send(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": session, "update": body},
        }
    )


def main() -> int:
    if MODE == "crash":
        sys.stderr.write("fake agent: fatal startup error\n")
        return 3

    if MODE == "noise":
        # Real agents print banners; a stray line must not kill the session.
        sys.stdout.write("OpenCode v1.2.3\n")
        sys.stdout.write("[info] starting up\n")
        sys.stdout.flush()

    session_id = "sess-1"

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        message = json.loads(line)
        method = message.get("method")
        msg_id = message.get("id")

        if method == "initialize":
            if MODE == "hang":
                continue

            # Validate params the way the real agents do. Both Gemini CLI and
            # OpenCode reject a clientInfo without `version` with -32602, and a
            # lenient fake let that bug reach integration instead of unit tests.
            params = message.get("params") or {}
            info = params.get("clientInfo") or {}
            if not isinstance(info.get("version"), str) or not info.get("name"):
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {
                            "code": -32602,
                            "message": "Invalid params: clientInfo.name and .version required",
                        },
                    }
                )
                continue

            version = 99 if MODE == "bad_version" else 1
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": version,
                        "agentInfo": {"name": "fake-agent", "version": "0.0.1"},
                        "agentCapabilities": {
                            "loadSession": True,
                            "promptCapabilities": {"image": True},
                        },
                        "authMethods": [],
                    },
                }
            )

        elif method == "session/new":
            result: dict[str, object] = (
                {} if MODE == "no_session" else {"sessionId": session_id}
            )
            send({"jsonrpc": "2.0", "id": msg_id, "result": result})

        elif method == "session/prompt":
            if MODE == "error":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32000, "message": "model unavailable"},
                    }
                )
                continue

            if MODE == "thought":
                update(
                    session_id,
                    {
                        "sessionUpdate": "agent_thought_chunk",
                        "content": {"type": "text", "text": "thinking hard"},
                    },
                )

            if MODE == "permission":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": 9001,
                        "method": "session/request_permission",
                        "params": {
                            "sessionId": session_id,
                            "toolCall": {"title": "rm -rf /tmp/x"},
                            "options": [
                                {"optionId": "allow", "name": "Allow"},
                                {"optionId": "reject", "name": "Reject"},
                            ],
                        },
                    }
                )
                # Wait for the client's answer before finishing the turn.
                for reply_raw in sys.stdin:
                    reply = json.loads(reply_raw.strip() or "{}")
                    if reply.get("id") == 9001:
                        outcome = json.dumps(reply.get("result", {}))
                        update(
                            session_id,
                            {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": f"outcome={outcome}"},
                            },
                        )
                        break
                send({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})
                continue

            if MODE == "readfile":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": 9002,
                        "method": "fs/read_text_file",
                        "params": {"sessionId": session_id, "path": "target.txt"},
                    }
                )
                for reply_raw in sys.stdin:
                    reply = json.loads(reply_raw.strip() or "{}")
                    if reply.get("id") == 9002:
                        body = reply.get("result", {}).get("content")
                        err = (
                            reply.get("error", {}).get("message") if "error" in reply else None
                        )
                        text = f"read={body!r}" if err is None else f"error={err!r}"
                        update(
                            session_id,
                            {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": text},
                            },
                        )
                        break
                send({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})
                continue

            # Streaming: several chunks, exactly as a real agent emits them.
            update(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "Hello "},
                },
            )
            update(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "world"},
                },
            )
            update(
                session_id,
                {
                    "sessionUpdate": "tool_call",
                    "title": "Read",
                    "status": "pending",
                    "kind": "read",
                },
            )
            update(
                session_id,
                {"sessionUpdate": "tool_call_update", "title": "Read", "status": "completed"},
            )
            send({"jsonrpc": "2.0", "id": msg_id, "result": {"stopReason": "end_turn"}})

        elif method == "session/cancel":
            update(
                session_id,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "[cancelled]"},
                },
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())
