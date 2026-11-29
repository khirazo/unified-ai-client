"""Contract tests for the ACP stdio transport using a fake subprocess."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from acp.schema import RequestPermissionResponse

from acpbox.acp_stdio import AcpRunner, AcpStdioError, _resolve_command


def test_resolve_command_uses_path_for_a_bare_executable(monkeypatch: pytest.MonkeyPatch):
    """A bare executable uses the platform-aware PATH lookup."""
    calls: list[tuple[str, str | None]] = []

    def _which(command: str, path: str | None = None) -> str:
        calls.append((command, path))
        return r"C:\Users\example\AppData\Roaming\npm\bob.cmd"

    monkeypatch.setattr("acpbox.acp_stdio.shutil.which", _which)

    assert _resolve_command(["bob", "acp"], {"PATH": r"C:\npm"}) == [
        r"C:\Users\example\AppData\Roaming\npm\bob.cmd",
        "acp",
    ]
    assert calls == [("bob", r"C:\npm")]


def test_resolve_command_preserves_explicit_executable_path(monkeypatch: pytest.MonkeyPatch):
    """An explicitly configured executable path is not changed."""
    monkeypatch.setattr(
        "acpbox.acp_stdio.shutil.which",
        lambda *_args, **_kwargs: pytest.fail("explicit paths must not be resolved"),
    )

    command = [r"C:\tools\bob.cmd", "acp"]

    assert _resolve_command(command, {"PATH": r"C:\npm"}) == command


_FAKE_AGENT = '''
import json
import os
import sys
import time


trace_path = os.environ.get("FAKE_ACP_TRACE")
scenario = sys.argv[1]
session_number = 0


def write(message):
    print(json.dumps(message), flush=True)


def trace(message):
    if trace_path:
        with open(trace_path, "a", encoding="utf-8") as output:
            output.write(json.dumps(message) + "\\n")


for line in sys.stdin:
    message = json.loads(line)
    trace(message)
    method = message.get("method")
    if method == "initialize":
        if scenario == "startup_fail" and not os.path.exists(trace_path + ".failed"):
            open(trace_path + ".failed", "w").close()
            write({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32099, "message": "private"}})
            continue
        if scenario == "auth_initialize":
            write({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32000, "message": "secret-token", "data": {"token": "secret-token"}}})
            continue
        write({"jsonrpc": "2.0", "id": message["id"], "result": {"agentInfo": {"name": "fake"}}})
    elif method == "session/new":
        if scenario == "malformed":
            print("not-json", flush=True)
            continue
        session_number += 1
        write(
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {
                    "sessionId": f"session-{session_number}",
                    "modes": {"availableModes": [{"id": "ask"}, {"id": "plan"}]},
                },
            }
        )
    elif method == "session/set_mode":
        write({"jsonrpc": "2.0", "id": message["id"], "result": {}})
    elif method == "session/prompt":
        session_id = message["params"]["sessionId"]
        if scenario == "stderr_flood":
            sys.stderr.write("secret-token" + "x" * 200000 + "\\n")
            sys.stderr.flush()
        if message["params"]["prompt"][0].get("text") == "exit":
            sys.exit(1)
        if scenario == "agent_error":
            write({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32099, "message": "secret-token"}})
            continue
        if scenario == "auth_prompt":
            write({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32000, "message": "secret-token"}})
            continue
        if message["params"]["prompt"][0].get("text") == "slow":
            time.sleep(10)
            continue
        permission_id = f"permission-{session_id}"
        write(
            {
                "jsonrpc": "2.0",
                "id": permission_id,
                "method": "session/request_permission",
                "params": {"sessionId": session_id, "toolCall": {"toolCallId": "tool-1"},
                           "options": [] if scenario == "no_allow" else [{"kind": "allow_once", "optionId": "grant-123", "name": "Allow"}]},
            }
        )
        permission_reply = json.loads(next(sys.stdin))
        trace(permission_reply)
        write(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": f"reply {session_id}"},
                    },
                },
            }
        )
        if scenario == "stream_delay":
            time.sleep(10)
        write({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
'''


def _make_runner(tmp_path: Path, scenario: str = "normal", **kwargs) -> tuple[AcpRunner, Path]:
    script = tmp_path / "fake_acp_agent.py"
    trace = tmp_path / "trace.jsonl"
    script.write_text(_FAKE_AGENT, encoding="utf-8")
    runner = AcpRunner(
        [sys.executable, str(script), scenario],
        {"FAKE_ACP_TRACE": str(trace)},
        str(tmp_path),
        **kwargs,
    )
    return runner, trace


def _read_trace(trace: Path) -> list[dict]:
    return [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]


class TestAcpRunner:
    @pytest.mark.asyncio
    async def test_startup_authentication_error_gives_safe_remediation(self, tmp_path: Path):
        runner, _ = _make_runner(tmp_path, "auth_initialize")
        with pytest.raises(AcpStdioError) as exc:
            await runner.start()
        assert exc.value.code == "acp_auth_required"
        assert "authentication" in str(exc.value).lower()
        assert "secret-token" not in str(exc.value)
        assert runner._proc is None

    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.asyncio
    async def test_prompt_authentication_error_gives_safe_remediation(self, tmp_path: Path, stream: bool):
        runner, _ = _make_runner(tmp_path, "auth_prompt")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError) as exc:
                if stream:
                    _ = [event async for event in runner.run_turn_stream([{"type": "text", "text": "test"}])]
                else:
                    await runner.run_turn([{"type": "text", "text": "test"}])
            assert exc.value.code == "acp_auth_required"
            assert "secret-token" not in str(exc.value)
        finally:
            await runner.stop()
    @pytest.mark.asyncio
    async def test_pipe_drains_large_stderr_without_exposing_content(self, tmp_path: Path, capsys):
        runner, _ = _make_runner(tmp_path, "stderr_flood", stderr_mode="pipe")
        await runner.start()
        try:
            result = await asyncio.wait_for(runner.run_turn([{"type": "text", "text": "test"}]), 5)
            assert result[0] == "reply session-1"
        finally:
            await runner.stop()
        captured = capsys.readouterr()
        assert "secret-token" not in captured.err + captured.out
    @pytest.mark.asyncio
    async def test_failed_initialize_can_be_retried(self, tmp_path: Path):
        runner, trace = _make_runner(tmp_path, "startup_fail")
        try:
            with pytest.raises(AcpStdioError):
                await runner.start()
            await runner.start()
            assert len([m for m in _read_trace(trace) if m.get("method") == "initialize"]) == 2
            assert await runner.get_agent_models() == ["ask", "plan"]
        finally:
            await runner.stop()

    @pytest.mark.asyncio
    async def test_child_exit_recovers_for_next_turn(self, tmp_path: Path):
        runner, _ = _make_runner(tmp_path)
        await runner.start()
        try:
            with pytest.raises(AcpStdioError) as exc:
                await runner.run_turn([{"type": "text", "text": "exit"}])
            assert exc.value.code == "acp_eof"
            assert (await runner.run_turn([{"type": "text", "text": "next"}]))[0] == "reply session-1"
        finally:
            await runner.stop()
    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.asyncio
    async def test_agent_error_is_sanitized(self, tmp_path: Path, stream: bool):
        runner, _ = _make_runner(tmp_path, "agent_error")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError) as exc:
                if stream:
                    _ = [event async for event in runner.run_turn_stream([{"type": "text", "text": "test"}])]
                else:
                    await runner.run_turn([{"type": "text", "text": "test"}])
            assert "secret-token" not in str(exc.value)
            assert exc.value.code == "acp_agent_error"
        finally:
            await runner.stop()
    @pytest.mark.asyncio
    async def test_closing_stream_releases_runner_for_next_turn(self, tmp_path: Path):
        runner, _ = _make_runner(tmp_path, "stream_delay")
        await runner.start()
        try:
            stream = runner.run_turn_stream([{"type": "text", "text": "test"}])
            assert (await anext(stream))[0] == "text"
            await stream.aclose()
            assert await asyncio.wait_for(runner.get_agent_models(), 5) == ["ask", "plan"]
        finally:
            await runner.stop()
    @pytest.mark.asyncio
    async def test_timeout_restarts_runner_for_next_turn(self, tmp_path: Path):
        runner, _ = _make_runner(tmp_path)
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="timeout"):
                await runner.run_turn([{"type": "text", "text": "slow"}], request_timeout=0.3)
            result = await asyncio.wait_for(runner.run_turn([{"type": "text", "text": "next"}]), 5)
            assert result[0] == "reply session-1"
        finally:
            await runner.stop()

    @pytest.mark.asyncio
    async def test_cancelled_turn_restarts_runner_for_next_turn(self, tmp_path: Path):
        runner, trace = _make_runner(tmp_path)
        await runner.start()
        try:
            task = asyncio.create_task(runner.run_turn([{"type": "text", "text": "slow"}]))
            for _ in range(100):
                if trace.exists() and any(m.get("method") == "session/prompt" for m in _read_trace(trace)):
                    break
                await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            result = await asyncio.wait_for(runner.run_turn([{"type": "text", "text": "next"}]), 5)
            assert result[0] == "reply session-1"
        finally:
            await runner.stop()
    @pytest.mark.asyncio
    async def test_runner_uses_modes_and_allows_permissions_for_repeated_turns(self, tmp_path: Path):
        """The runner selects the requested mode and handles permissions on every new session."""
        runner, trace = _make_runner(tmp_path, permission_policy="allow_once")
        await runner.start()
        try:
            assert await runner.get_agent_models() == ["ask", "plan"]
            first = await runner.run_turn([{"type": "text", "text": "first"}], mode_id="ask")
            second = await runner.run_turn([{"type": "text", "text": "second"}], mode_id="ask")
        finally:
            await runner.stop()

        assert first[:2] == ("reply session-2", "end_turn")
        assert second[:2] == ("reply session-3", "end_turn")
        messages = _read_trace(trace)
        assert [message["params"]["modeId"] for message in messages if message.get("method") == "session/set_mode"] == ["ask", "ask"]
        assert [message["result"] for message in messages if isinstance(message.get("id"), str) and message["id"].startswith("permission-")] == [{"outcome": {"outcome": "selected", "optionId": "grant-123"}}] * 2

    @pytest.mark.asyncio
    async def test_runner_streams_text_and_allows_permission(self, tmp_path: Path):
        """Streaming returns agent text while answering a permission request."""
        runner, trace = _make_runner(tmp_path, permission_policy="allow_once")
        await runner.start()
        try:
            events = [event async for event in runner.run_turn_stream([{"type": "text", "text": "stream"}], mode_id="plan")]
        finally:
            await runner.stop()

        assert events == [("text", "reply session-1"), ("done", "end_turn")]
        assert {"outcome": {"outcome": "selected", "optionId": "grant-123"}} in [message.get("result") for message in _read_trace(trace)]

    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.asyncio
    async def test_default_policy_denies_permission(self, tmp_path: Path, stream: bool):
        runner, trace = _make_runner(tmp_path)
        await runner.start()
        try:
            if stream:
                _ = [event async for event in runner.run_turn_stream([{"type": "text", "text": "test"}])]
            else:
                await runner.run_turn([{"type": "text", "text": "test"}])
        finally:
            await runner.stop()
        result = next(m["result"] for m in _read_trace(trace) if str(m.get("id", "")).startswith("permission-"))
        assert result == {"outcome": {"outcome": "cancelled"}}
        RequestPermissionResponse.model_validate(result)

    @pytest.mark.asyncio
    async def test_allow_once_without_an_offered_option_cancels(self, tmp_path: Path):
        runner, trace = _make_runner(tmp_path, "no_allow", permission_policy="allow_once")
        await runner.start()
        try:
            await runner.run_turn([{"type": "text", "text": "test"}])
        finally:
            await runner.stop()
        result = next(m["result"] for m in _read_trace(trace) if str(m.get("id", "")).startswith("permission-"))
        assert result == {"outcome": {"outcome": "cancelled"}}
        RequestPermissionResponse.model_validate(result)

    @pytest.mark.asyncio
    async def test_runner_wraps_malformed_agent_message_as_transport_error(self, tmp_path: Path):
        """Malformed JSON-RPC output is reported as an ACP transport error."""
        runner, _ = _make_runner(tmp_path, "malformed")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="Invalid JSON-RPC message"):
                await runner.get_agent_models()
        finally:
            await runner.stop()
