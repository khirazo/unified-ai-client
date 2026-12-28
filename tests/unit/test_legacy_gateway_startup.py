"""ACPBox gateway startup behavior retained during gateway retirement."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

import pytest

ROOT = Path(__file__).resolve().parents[2]
_FAKE_AGENT = """
import json
import os
import sys

trace_path = os.environ["FAKE_ACP_TRACE"]


def write(message):
    print(json.dumps(message), flush=True)


def trace(message):
    with open(trace_path, "a", encoding="utf-8") as output:
        output.write(json.dumps(message) + "\\n")


for line in sys.stdin:
    message = json.loads(line)
    trace(message)
    method = message.get("method")
    if method == "initialize":
        write({"jsonrpc": "2.0", "id": message["id"], "result": {"agentInfo": {"name": "gateway-fake"}}})
    elif method == "session/new":
        write({
            "jsonrpc": "2.0",
            "id": message["id"],
            "result": {
                "sessionId": "gateway-session",
                "configOptions": [{
                    "id": "model-key",
                    "category": "model",
                    "type": "select",
                    "currentValue": "gateway-fake-model",
                    "options": [{"value": "gateway-fake-model", "name": "Launcher fake model"}],
                }],
            },
        })
    elif method == "session/set_config_option":
        write({
            "jsonrpc": "2.0",
            "id": message["id"],
            "result": {
                "configOptions": [{
                    "id": "model-key",
                    "category": "model",
                    "type": "select",
                    "currentValue": message["params"]["value"],
                    "options": [{"value": "gateway-fake-model", "name": "Launcher fake model"}],
                }],
            },
        })
    elif method == "session/prompt":
        write({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": message["params"]["sessionId"],
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "gateway fake reply"},
                },
            },
        })
        write({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
"""


def _available_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _wait_for_json(url: str, process: subprocess.Popen[str]) -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output, _ = process.communicate(timeout=1)
            raise AssertionError(f"Launcher stopped before serving {url}: {output}")
        try:
            with urlopen(url, timeout=1) as response:
                return json.loads(response.read())
        except OSError:
            time.sleep(0.2)
    process.terminate()
    output, _ = process.communicate(timeout=5)
    raise AssertionError(f"Launcher did not serve {url}: {output}")


def _wait_for_listener_to_close(port: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            if listener.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(0.1)
    raise AssertionError(f"Launcher listener remained open on port {port} after shutdown")


def _stop_gateway(process: subprocess.Popen[str], port: int) -> None:
    if process.poll() is None:
        process.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGTERM)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)
    if process.stdout:
        process.stdout.close()
    assert process.poll() is not None
    _wait_for_listener_to_close(port)


@pytest.mark.parametrize("entrypoint,workers,enabled", [
    ("cli", 1, True), ("uvicorn", 1, True), ("cli", 1, False),
    pytest.param("cli", 2, True, marks=pytest.mark.skipif(sys.platform == "win32",
                 reason="Windows multi-worker event loop does not support ACP subprocesses")),
])
def test_startup_options_in_foreground_process(tmp_path: Path, entrypoint: str, workers: int, enabled: bool):
    """Foreground logs and discovery sessions follow the worker count and opt-out."""
    script = tmp_path / "fake_agent.py"
    script.write_text(_FAKE_AGENT, encoding="utf-8")
    trace = tmp_path / "trace.jsonl"
    log = tmp_path / "gateway.log"
    port = _available_loopback_port()
    environment = os.environ.copy()
    environment.update({
        "ACPBOX_ACP_COMMAND": json.dumps([sys.executable, str(script)]),
        "ACPBOX_ACP_ENV": json.dumps({"FAKE_ACP_TRACE": str(trace)}),
        "ACPBOX_ACP_WORKSPACE": str(tmp_path),
        "ACPBOX_ACP_STDERR": "pipe",
        "ACPBOX_ACP_LOG_STARTUP_OPTIONS": str(enabled).lower(),
        "ACPBOX_GATEWAY_PORT": str(port),
        "ACPBOX_GATEWAY_WORKERS": str(workers),
    })
    if entrypoint == "cli":
        command = [sys.executable, "-c", "from acpbox.cli import main; main()"]
    else:
        command = [sys.executable, "-m", "uvicorn", "acpbox.main:create_app", "--factory",
                   "--host", "127.0.0.1", "--port", str(port)]
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(command, cwd=ROOT, env=environment, stdout=output, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0)
        try:
            _wait_for_json(f"http://127.0.0.1:{port}/openapi.json", process)
            deadline = time.monotonic() + 15
            while enabled and time.monotonic() < deadline:
                if log.read_text(encoding="utf-8").count("ACP options: discovery complete") >= workers:
                    break
                time.sleep(0.1)
        finally:
            _stop_gateway(process, port)
    text = log.read_text(encoding="utf-8")
    messages = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert text.count("ACP options: discovery started") == (workers if enabled else 0)
    assert text.count("ACP options: discovery complete") == (workers if enabled else 0)
    assert sum(m.get("method") == "session/new" for m in messages) == (workers if enabled else 0)
    assert not any(m.get("method") == "session/prompt" for m in messages)


