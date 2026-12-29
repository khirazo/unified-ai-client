"""Fake ACP agent that emits invalid then valid JSON in one session."""

import json
import os
import sys
import time

session_count = 0
prompt_count = 0
trace_path = os.environ["FAKE_ACP_TRACE"]


def send(message: dict[str, object]) -> None:
    print(json.dumps(message), flush=True)


def trace(message: dict[str, object]) -> None:
    with open(trace_path, "a", encoding="utf-8") as trace_file:
        trace_file.write(json.dumps(message) + "\n")


for line in sys.stdin:
    request = json.loads(line)
    trace(request)
    method = request.get("method")
    if method == "initialize":
        if os.environ.get("FAKE_ACP_MALFORMED_RESPONSE") == "1":
            send({"jsonrpc": "2.0", "id": request["id"], "result": {"invalid": True}})
            sys.exit(0)
        send({"jsonrpc": "2.0", "id": request["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        error_kind = os.environ.get("FAKE_ACP_SESSION_ERROR")
        if error_kind:
            code = -32000 if error_kind == "auth" else -32001
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request["id"],
                    "error": {"code": code, "message": "private agent detail"},
                }
            )
            continue
        session_count += 1
        send(
            {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {
                    "sessionId": f"fake-session-{session_count}",
                    "models": {
                        "currentModelId": "fake-agent",
                        "availableModels": [{"modelId": "fake-agent", "name": "Fake Agent"}],
                    },
                },
            }
        )
    elif method == "session/prompt":
        prompt_count += 1
        session_id = request["params"]["sessionId"]
        delay = float(os.environ.get("FAKE_ACP_PROMPT_DELAY", "0"))
        if delay > 0:
            time.sleep(delay)
        update_count = int(os.environ.get("FAKE_ACP_FLOOD_UPDATES", "0"))
        if update_count:
            for index in range(update_count):
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": session_id,
                            "update": {
                                "sessionUpdate": "future_update",
                                "sequence": index,
                            },
                        },
                    }
                )
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request["id"],
                    "result": {"stopReason": "end_turn"},
                }
            )
            continue
        if os.environ.get("FAKE_ACP_INTERLEAVED_UPDATES") == "1":
            updates = [
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "hello"},
                },
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": "thinking"},
                },
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tool-1",
                    "title": "Run command",
                    "kind": "execute",
                    "status": "in_progress",
                    "rawInput": {"command": "private"},
                },
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tool-1",
                    "status": "completed",
                },
                {
                    "sessionUpdate": "plan",
                    "entries": [
                        {
                            "content": "Finish the request",
                            "priority": "high",
                            "status": "completed",
                        }
                    ],
                },
                {
                    "sessionUpdate": "future_update",
                    "futureField": {"preserved": True},
                },
            ]
            for update in updates:
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {"sessionId": session_id, "update": update},
                    }
                )
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request["id"],
                    "result": {"stopReason": "end_turn"},
                }
            )
            continue
        if os.environ.get("FAKE_ACP_STREAM") == "1":
            for index, text in enumerate(("hello", " world")):
                send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/update",
                        "params": {
                            "sessionId": session_id,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": text},
                            },
                        },
                    }
                )
                if index == 0 and os.environ.get("FAKE_ACP_STREAM_DELAY") == "1":
                    time.sleep(30)
                else:
                    time.sleep(0.01)
            send(
                {
                    "jsonrpc": "2.0",
                    "id": request["id"],
                    "result": {"stopReason": "end_turn"},
                }
            )
            continue
        always_invalid = os.environ.get("FAKE_ACP_ALWAYS_INVALID") == "1"
        if os.environ.get("FAKE_ACP_TOOL_CALL") == "1":
            response_text = '<tool_call>{"name":"lookup","arguments":{"key":"title"}}</tool_call>'
        else:
            response_text = (
                "invalid json"
                if always_invalid or prompt_count == 1
                else '{"label":"ready"}'
            )
        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": response_text},
                    },
                },
            }
        )
        send(
            {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {"stopReason": "end_turn"},
            }
        )
    else:
        send(
            {
                "jsonrpc": "2.0",
                "id": request["id"],
                "error": {"code": -32601, "message": "Method not found"},
            }
        )

if os.environ.get("FAKE_ACP_EXIT_BULK") == "1":
    sys.stdout.write("x" * (1024 * 1024))
    sys.stdout.flush()
    marker = os.environ.get("FAKE_ACP_EXIT_MARKER")
    if marker:
        with open(marker, "w", encoding="utf-8") as marker_file:
            marker_file.write("finished")
