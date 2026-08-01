"""Fake tier B agents, emitting the event shapes captured from the real binaries.

Two modes matching the two lifecycles that make tier B awkward:

``claude``  reads user messages from stdin forever, streaming text_delta events
``codex``   prints one turn's events and exits, as ``codex exec`` does
"""

from __future__ import annotations

import json
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "claude"
VARIANT = sys.argv[2] if len(sys.argv) > 2 else "normal"


def send(payload: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def claude_turn(prompt: str) -> None:
    send({"type": "system", "subtype": "init", "model": "claude-opus-5"})

    if VARIANT == "tool":
        send(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_start",
                    "content_block": {"type": "tool_use", "name": "Read"},
                },
            }
        )

    if VARIANT == "thinking":
        send(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "thinking_delta", "thinking": "let me think"},
                },
            }
        )

    for piece in ("PO", "NG"):
        send(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": piece},
                },
            }
        )

    if VARIANT == "error":
        send(
            {"type": "result", "subtype": "error", "is_error": True, "result": "quota exceeded"}
        )
    else:
        send({"type": "result", "subtype": "success", "is_error": False, "result": "PONG"})


def main() -> int:
    if MODE == "claude":
        # Human-readable noise on stdout, as real agents emit.
        if VARIANT == "noise":
            sys.stdout.write("Reading additional input from stdin...\n")
            sys.stdout.flush()
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            content = message.get("message", {}).get("content", [])
            prompt = content[0].get("text", "") if content else ""
            claude_turn(prompt)
        return 0

    # codex: one turn per process, then exit.
    if VARIANT == "needs_eof":
        # Real ``codex exec`` appends stdin to the prompt and blocks until EOF.
        sys.stdin.read()

    send({"type": "thread.started", "thread_id": "019fa9e7-thread"})
    send({"type": "turn.started"})

    if VARIANT == "authfail":
        # The exact nested shape captured on the reference machine.
        inner = json.dumps(
            {
                "type": "error",
                "status": 400,
                "error": {
                    "type": "invalid_request_error",
                    "message": "The 'gpt-5.3-codex' model is not supported when using "
                    "Codex with a ChatGPT account.",
                },
            }
        )
        send({"type": "error", "message": inner})
        send({"type": "turn.failed", "error": {"message": inner}})
        return 0

    if VARIANT == "tool":
        send(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "ls -la",
                    "status": "completed",
                },
            }
        )

    send({"type": "item.completed", "item": {"type": "assistant_message", "text": "PONG"}})
    send({"type": "turn.completed", "usage": {"total_tokens": 42}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
