"""Fake ACP agent that leaves a delayed marker if its child survives cleanup."""

import json
import os
import subprocess
import sys
import time

marker_path = os.environ["FAKE_ACP_CHILD_MARKER"]
child = subprocess.Popen(
    [
        sys.executable,
        "-c",
        "import pathlib, time; time.sleep(0.8); pathlib.Path(r'"
        + marker_path
        + "').write_text('survived', encoding='utf-8')",
    ],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)


def send(message: dict[str, object]) -> None:
    print(json.dumps(message), flush=True)


for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": request["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        send(
            {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {
                    "sessionId": "descendant-session",
                    "models": {
                        "currentModelId": "fake-agent",
                        "availableModels": [{"modelId": "fake-agent", "name": "Fake Agent"}],
                    },
                },
            }
        )
    elif method == "session/prompt":
        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": "descendant-session",
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "started"},
                    },
                },
            }
        )
        time.sleep(30)
