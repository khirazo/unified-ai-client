"""Contracts for the host startup wrappers."""

import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_host_launchers_prefer_locked_uv_and_preserve_safe_fallbacks():
    """Both host wrappers use locked uv before existing environments."""
    powershell = (ROOT / "llm-via-acp.ps1").read_text(encoding="utf-8")
    shell = (ROOT / "llm-via-acp.sh").read_text(encoding="utf-8")

    assert (ROOT / "uv.lock").is_file()
    assert "& $uv.Source run --locked -- acpbox" in powershell
    assert "uv run --locked -- acpbox" in shell
    assert ".venv" in powershell
    assert ".venv" in shell
    assert "pip install" not in powershell
    assert "pip install" not in shell


def test_host_launchers_pass_an_absolute_config_path_through_environment():
    """Wrappers set ACPBOX_CONFIG_PATH before entering the checkout root."""
    powershell = (ROOT / "llm-via-acp.ps1").read_text(encoding="utf-8")
    shell = (ROOT / "llm-via-acp.sh").read_text(encoding="utf-8")

    assert "ACPBOX_CONFIG_PATH" in powershell
    assert "[System.IO.Path]::GetFullPath" in powershell
    assert "ACPBOX_CONFIG_PATH" in shell
    assert "cd \"`$repository_root\"".replace("`$", "$") in shell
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
        write({"jsonrpc": "2.0", "id": message["id"], "result": {"agentInfo": {"name": "launcher-fake"}}})
    elif method == "session/new":
        write({
            "jsonrpc": "2.0",
            "id": message["id"],
            "result": {
                "sessionId": "launcher-session",
                "configOptions": [{
                    "id": "model-key",
                    "category": "model",
                    "type": "select",
                    "currentValue": "launcher-fake-model",
                    "options": [{"value": "launcher-fake-model", "name": "Launcher fake model"}],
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
                    "options": [{"value": "launcher-fake-model", "name": "Launcher fake model"}],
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
                    "content": {"type": "text", "text": "launcher fake reply"},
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


def _stop_launcher(process: subprocess.Popen[str], port: int) -> None:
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
            _stop_launcher(process, port)
    text = log.read_text(encoding="utf-8")
    messages = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert text.count("ACP options: discovery started") == (workers if enabled else 0)
    assert text.count("ACP options: discovery complete") == (workers if enabled else 0)
    assert sum(m.get("method") == "session/new" for m in messages) == (workers if enabled else 0)
    assert not any(m.get("method") == "session/prompt" for m in messages)


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises the Windows PowerShell launcher")
def test_powershell_launcher_serves_fake_agent_from_external_directory(tmp_path: Path):
    """The launcher resolves config before entering the checkout and stops cleanly."""
    outside = tmp_path / "outside checkout"
    outside.mkdir()
    workspace = tmp_path / "workspace with spaces"
    workspace.mkdir()
    script = tmp_path / "fake_acp_agent.py"
    trace = tmp_path / "trace.jsonl"
    config = outside / "config with spaces.yaml"
    port = _available_loopback_port()
    script.write_text(_FAKE_AGENT, encoding="utf-8")
    config.write_text(
        "\n".join([
            "acp:",
            "  command:",
            f"    - {json.dumps(sys.executable)}",
            f"    - {json.dumps(str(script))}",
            "  env:",
            f"    FAKE_ACP_TRACE: {json.dumps(str(trace))}",
            f"  workspace: {json.dumps(str(workspace))}",
            "  stderr: pipe",
            "gateway:",
            '  host: "127.0.0.1"',
            f"  port: {port}",
            "  workers: 1",
        ]),
        encoding="utf-8",
    )
    environment = os.environ.copy()
    for name in list(environment):
        if name.startswith("ACPBOX_"):
            environment.pop(name)
    process = subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "llm-via-acp.ps1"),
            "-ConfigPath",
            str(config),
        ],
        cwd=outside,
        env=environment,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        models = _wait_for_json(f"http://127.0.0.1:{port}/v1/models", process)
        assert [model["id"] for model in models["data"]] == ["launcher-fake-model"]
        request = Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps({
                "model": "launcher-fake-model",
                "messages": [{"role": "user", "content": "hello"}],
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            payload = json.loads(response.read())
        assert payload["choices"][0]["message"]["content"] == "launcher fake reply"
        sessions = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        assert any(
            message.get("method") == "session/new"
            and message["params"]["cwd"] == str(workspace.resolve())
            for message in sessions
        )
    finally:
        _stop_launcher(process, port)


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises the Windows PowerShell launcher")
@pytest.mark.parametrize("runtime", ["venv", "prepared-python"])
def test_powershell_launcher_uses_fallback_runtime_without_uv(tmp_path: Path, runtime: str):
    """The checkout venv and prepared Python paths start a fake ACP agent."""
    launcher_root = tmp_path / f"{runtime} launcher"
    launcher_root.mkdir()
    shutil.copy2(ROOT / "llm-via-acp.ps1", launcher_root / "llm-via-acp.ps1")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = tmp_path / "fake_acp_agent.py"
    trace = tmp_path / "trace.jsonl"
    config = tmp_path / "config.yaml"
    port = _available_loopback_port()
    wrapper = (
        launcher_root / ".venv" / "Scripts" / "python.cmd"
        if runtime == "venv"
        else tmp_path / "prepared-python" / "python.cmd"
    )
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text(f'@echo off\r\n"{sys.executable}" %*\r\n', encoding="utf-8")
    script.write_text(_FAKE_AGENT, encoding="utf-8")
    config.write_text(
        "\n".join([
            "acp:",
            "  command:",
            f"    - {json.dumps(sys.executable)}",
            f"    - {json.dumps(str(script))}",
            "  env:",
            f"    FAKE_ACP_TRACE: {json.dumps(str(trace))}",
            f"  workspace: {json.dumps(str(workspace))}",
            "  stderr: pipe",
            "gateway:",
            '  host: "127.0.0.1"',
            f"  port: {port}",
            "  workers: 1",
        ]),
        encoding="utf-8",
    )
    environment = os.environ.copy()
    for name in list(environment):
        if name.startswith("ACPBOX_"):
            environment.pop(name)
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    environment["PATH"] = os.pathsep.join([str(wrapper.parent), str(system32)])
    powershell = shutil.which("powershell.exe")
    assert powershell is not None
    process = subprocess.Popen(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(launcher_root / "llm-via-acp.ps1"),
            "-ConfigPath",
            str(config),
        ],
        cwd=tmp_path,
        env=environment,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        models = _wait_for_json(f"http://127.0.0.1:{port}/v1/models", process)
        assert [model["id"] for model in models["data"]] == ["launcher-fake-model"]
    finally:
        _stop_launcher(process, port)


@pytest.mark.skipif(sys.platform == "win32", reason="Exercises the POSIX Bash launcher")
@pytest.mark.parametrize("runtime", ["uv", "venv", "prepared-python"])
def test_bash_launcher_serves_fake_agent_from_external_directory(tmp_path: Path, runtime: str):
    """The Bash launcher serves a fake agent with each runtime choice."""
    outside = tmp_path / "outside checkout"
    outside.mkdir()
    launcher_root = ROOT if runtime == "uv" else tmp_path / "launcher checkout"
    if runtime != "uv":
        launcher_root.mkdir()
        launcher = launcher_root / "llm-via-acp.sh"
        shutil.copy2(ROOT / "llm-via-acp.sh", launcher)
        launcher.chmod(0o755)
        if runtime == "venv":
            (launcher_root / ".venv").symlink_to(
                Path(sys.executable).parent.parent,
                target_is_directory=True,
            )
            runtime_directory = launcher_root / ".venv" / "bin"
        else:
            runtime_directory = tmp_path / "prepared python" / "bin"
            runtime_directory.mkdir(parents=True)
            site_packages = (
                Path(sys.executable).parent.parent
                / "lib"
                / f"python{sys.version_info.major}.{sys.version_info.minor}"
                / "site-packages"
            )
            python_wrapper = runtime_directory / "python3"
            python_wrapper.write_text(
                "\n".join([
                    "#!/bin/sh",
                    f"export PYTHONPATH={shlex.quote(str(site_packages))}${{PYTHONPATH:+:$PYTHONPATH}}",
                    f"exec {shlex.quote(sys.executable)} \"$@\"",
                    "",
                ]),
                encoding="utf-8",
            )
            python_wrapper.chmod(0o755)
    workspace = tmp_path / "workspace with spaces"
    workspace.mkdir()
    script = tmp_path / "fake_acp_agent.py"
    trace = tmp_path / "trace.jsonl"
    config = outside / "config with spaces.yaml"
    port = _available_loopback_port()
    script.write_text(_FAKE_AGENT, encoding="utf-8")
    config.write_text(
        "\n".join([
            "acp:",
            "  command:",
            f"    - {json.dumps(sys.executable)}",
            f"    - {json.dumps(str(script))}",
            "  env:",
            f"    FAKE_ACP_TRACE: {json.dumps(str(trace))}",
            f"  workspace: {json.dumps(str(workspace))}",
            "  stderr: pipe",
            "gateway:",
            '  host: "127.0.0.1"',
            f"  port: {port}",
            "  workers: 1",
        ]),
        encoding="utf-8",
    )
    environment = os.environ.copy()
    for name in list(environment):
        if name.startswith("ACPBOX_"):
            environment.pop(name)
    environment["UV_PROJECT_ENVIRONMENT"] = str(tmp_path / ".venv")
    if runtime != "uv":
        environment["PATH"] = os.pathsep.join([
            str(runtime_directory),
            "/usr/bin",
            "/bin",
        ])
    process = subprocess.Popen(
        [str(launcher_root / "llm-via-acp.sh"), "--config", str(config)],
        cwd=outside,
        env=environment,
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        models = _wait_for_json(f"http://127.0.0.1:{port}/v1/models", process)
        assert [model["id"] for model in models["data"]] == ["launcher-fake-model"]
        request = Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps({
                "model": "launcher-fake-model",
                "messages": [{"role": "user", "content": "hello"}],
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            payload = json.loads(response.read())
        assert payload["choices"][0]["message"]["content"] == "launcher fake reply"
        sessions = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        assert any(
            message.get("method") == "session/new"
            and message["params"]["cwd"] == str(workspace.resolve())
            for message in sessions
        )
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGINT)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=10)
        if process.stdout:
            process.stdout.close()
        assert process.poll() is not None
        _wait_for_listener_to_close(port)
