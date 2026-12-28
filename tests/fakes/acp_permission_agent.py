"""Fake ACP agent that requests one tool permission during a prompt."""

import json
import os
import sys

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
        send({"jsonrpc": "2.0", "id": request["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        send(
            {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {
                    "sessionId": "permission-session",
                    "models": {
                        "currentModelId": "fake-agent",
                        "availableModels": [{"modelId": "fake-agent", "name": "Fake Agent"}],
                    },
                },
            }
        )
    elif method == "session/prompt":
        permission_kind = os.environ.get("FAKE_ACP_PERMISSION_KIND", "allow_once")
        send(
            {
                "jsonrpc": "2.0",
                "id": 100,
                "method": "session/request_permission",
                "params": {
                    "sessionId": request["params"]["sessionId"],
                    "options": [
                        {"optionId": "permission-once", "kind": permission_kind, "name": "One time"}
                    ],
                    "toolCall": {
                        "toolCallId": "tool-1",
                        "title": "Read a test fixture",
                        "kind": "read",
                        "status": "pending",
                    },
                },
            }
        )
        trace(json.loads(sys.stdin.readline()))
        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": request["params"]["sessionId"],
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "permission handled"},
                    },
                },
            }
        )
        send({"jsonrpc": "2.0", "id": request["id"], "result": {"stopReason": "end_turn"}})
    else:
        send(
            {
                "jsonrpc": "2.0",
                "id": request["id"],
                "error": {"code": -32601, "message": "Method not found"},
            }
        )
