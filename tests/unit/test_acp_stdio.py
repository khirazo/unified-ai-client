"""Contract tests for the ACP stdio transport using a fake subprocess."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from acp.schema import RequestPermissionResponse

from acpbox.acp_stdio import AcpRunner, AcpRunnerPool, AcpStdioError, _resolve_command, get_agent_models


@pytest.mark.parametrize("launch_path", ["runner", "one_shot"])
@pytest.mark.asyncio
async def test_launch_error_names_executable_without_exposing_environment_values(
    launch_path: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    async def _fail_launch(*_args, **_kwargs):
        raise FileNotFoundError("private path details")

    monkeypatch.setattr("acpbox.acp_stdio.asyncio.create_subprocess_exec", _fail_launch)
    command = [r"C:\private\bin\missing-agent.cmd", "private-argument"]
    environment = {"PRIVATE_MARKER": "private-environment-value"}

    with pytest.raises(AcpStdioError, match="missing-agent.cmd") as exc_info:
        if launch_path == "runner":
            await AcpRunner(command, environment, str(tmp_path)).start()
        else:
            await get_agent_models(command, environment, str(tmp_path))

    assert exc_info.value.code == "acp_launch_error"
    assert "private" not in str(exc_info.value)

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
        if scenario in ("discovery_eof", "discovery_auth") and not os.path.exists(trace_path + ".failed"):
            open(trace_path + ".failed", "w").close()
            if scenario == "discovery_eof":
                sys.exit(0)
            write({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32000, "message": "private"}})
            continue
        if scenario == "startup_delay" and not os.path.exists(trace_path + ".delayed"):
            open(trace_path + ".delayed", "w").close()
            time.sleep(10)
        if scenario == "malformed":
            print("not-json", flush=True)
            continue
        session_number += 1
        config_options = []
        if scenario in ("capabilities", "unconfirmed", "legacy_update", "foreign_update",
                        "permission_during_set", "colliding_request", "setter_update", "foreign_setter_update",
                        "effort_changes_model"):
            config_options = [
                {"id": "model-key", "category": "model", "type": "select", "name": "Model",
                 "currentValue": "model-b", "options": [
                     {"group": "Models", "options": [{"value": "model-a", "name": "Model A"},
                                                       {"value": "model-b", "name": "Model B"}]}]},
                {"id": "effort-key", "category": "thought_level", "type": "select", "name": "Effort",
                 "currentValue": "high", "options": [{"value": "low", "name": "Low"},
                                                          {"value": "high", "name": "High"}]},
            ]
        if scenario == "mode_option":
            config_options = [
                {"id": "mode-key", "category": "mode", "type": "select", "name": "Mode",
                 "currentValue": "review", "options": [{"value": "review", "name": "Review"}]},
                {"id": "other", "category": "other", "type": "select", "options": [{"value": "fake"}]},
                {"id": "invalid", "category": "model", "type": "select", "options": [{"value": 42}]},
            ]
        if scenario in ("mode_models", "mode_reject", "mode_auth", "mode_unconfirmed", "mode_delay"):
            config_options = [
                {"id": "mode-key", "category": "mode", "type": "select", "name": "Mode",
                 "currentValue": "ask", "options": [{"value": "ask", "name": "Ask"},
                                                        {"value": "plan", "name": "Plan"}]},
                {"id": "model-key", "category": "model", "type": "select", "name": "Model",
                 "currentValue": "model-a", "options": [{"value": "model-a", "name": "Model A"}]},
            ]
        if scenario == "stale_model":
            model_value = "model-a" if session_number == 1 else "model-b"
            config_options = [{"id": "model-key", "category": "model", "type": "select", "name": "Model",
                               "currentValue": model_value, "options": [{"value": model_value, "name": "Model"}]}]
        write(
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {
                    "sessionId": f"session-{session_number}",
                    "configOptions": config_options,
                    "modes": {"availableModes": [{"id": "ask"}, {"id": "plan"}]},
                },
            }
        )
    elif method == "session/set_mode":
        if scenario in ("legacy_update", "foreign_update"):
            write({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": "another-session" if scenario == "foreign_update" else message["params"]["sessionId"], "update": {
                    "sessionUpdate": "config_option_update", "configOptions": config_options}}})
        write({"jsonrpc": "2.0", "id": message["id"], "result": {}})
    elif method == "session/set_config_option":
        config_id = message["params"]["configId"]
        value = message["params"]["value"]
        if scenario == "mode_delay" and config_id == "mode-key":
            time.sleep(10)
        if scenario in ("mode_reject", "mode_auth") and config_id == "mode-key" and not os.path.exists(trace_path + ".rejected"):
            open(trace_path + ".rejected", "w").close()
            code = -32000 if scenario == "mode_auth" else -32099
            write({"jsonrpc": "2.0", "id": message["id"], "error": {"code": code, "message": "private"}})
            continue
        if scenario == "mode_unconfirmed" and config_id == "mode-key" and not os.path.exists(trace_path + ".rejected"):
            open(trace_path + ".rejected", "w").close()
            write({"jsonrpc": "2.0", "id": message["id"], "result": {"configOptions": config_options}})
            continue
        if scenario in ("permission_during_set", "colliding_request") and config_id == "model-key":
            permission_id = message["id"] if scenario == "colliding_request" else "set-permission"
            write({"jsonrpc": "2.0", "id": permission_id, "method": "session/request_permission", "params": {
                "sessionId": message["params"]["sessionId"], "toolCall": {"toolCallId": "tool-1"},
                "options": [{"kind": "allow_once", "optionId": "grant-123", "name": "Allow"}]}})
            trace(json.loads(next(sys.stdin)))
        if config_id == "model-key":
            if scenario == "mode_models":
                config_options[1]["currentValue"] = value
            elif scenario != "unconfirmed":
                config_options[0]["currentValue"] = value
            if scenario != "mode_models":
                config_options[1]["options"] = [{"value": "high", "name": "High"}]
        elif config_id == "effort-key":
            config_options[1]["currentValue"] = value
            if scenario == "effort_changes_model":
                config_options[0]["currentValue"] = "model-b"
        elif config_id == "mode-key":
            config_options[0]["currentValue"] = value
            config_options[1]["currentValue"] = "model-b"
            config_options[1]["options"] = [{"value": "model-b", "name": "Model B"}]
        if scenario in ("setter_update", "foreign_setter_update"):
            sid = message["params"]["sessionId"] if scenario == "setter_update" else "another-session"
            write({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {
                "sessionUpdate": "config_option_update", "configOptions": config_options}}})
            result = {}
        else:
            result = {"configOptions": config_options}
        write({"jsonrpc": "2.0", "id": message["id"], "result": result})
    elif method == "session/prompt":
        session_id = message["params"]["sessionId"]
        if scenario == "delayed_prompt":
            time.sleep(10)
            continue
        if scenario == "client_tools":
            text = ('<tool_call>{"name":"read","arguments":{"path":"probe.txt"}}</tool_call>'
                    if session_number == 1 else 'File read.')
            write({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": session_id, "update": {"sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": text}}}})
            write({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
            continue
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
        permission_id = message["id"] if scenario == "colliding_prompt" else f"permission-{session_id}"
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
        if scenario == "stream_permission":
            write({"jsonrpc": "2.0", "id": "late-permission", "method": "session/request_permission",
                   "params": {"sessionId": session_id, "toolCall": {"toolCallId": "tool-1"}, "options": []}})
            trace(json.loads(next(sys.stdin)))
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


@pytest.mark.asyncio
async def test_pool_isolates_interrupted_fake_agent_from_concurrent_turn(tmp_path: Path):
    """Stopping an interrupted subprocess does not stop a different active runner."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    slow_runner, trace = _make_runner(first)
    fast_runner, _ = _make_runner(second)
    pool = AcpRunnerPool([slow_runner, fast_runner])
    await pool.start()
    slow = asyncio.create_task(pool.run_turn([{"type": "text", "text": "slow"}]))
    try:
        async with asyncio.timeout(5):
            while not trace.exists() or not any(m.get("method") == "session/prompt" for m in _read_trace(trace)):
                await asyncio.sleep(0.02)
        result = await asyncio.wait_for(pool.run_turn([{"type": "text", "text": "fast"}]), 5)
        assert result[0] == "reply session-1"
        assert not slow.done()
        slow.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slow
        assert (await asyncio.wait_for(pool.run_turn([{"type": "text", "text": "again"}]), 5))[0].startswith("reply")
    finally:
        if not slow.done():
            slow.cancel()
            await asyncio.gather(slow, return_exceptions=True)
        await pool.stop()


class TestAcpRunner:
    @pytest.mark.asyncio
    async def test_closed_stream_does_not_reuse_request_context(self, tmp_path: Path, caplog):
        """Closing an interrupted stream clears its lease before the runner is reused."""
        import logging
        from acpbox.acp_stdio import diagnostic_request_id

        runner, _ = _make_runner(tmp_path, "stream_delay")
        pool = AcpRunnerPool([runner])
        caplog.set_level(logging.INFO, logger="acpbox.acp_stdio")
        await pool.start()
        token = diagnostic_request_id.set("first-request")
        try:
            stream = pool.run_turn_stream([{"type": "text", "text": "hello"}])
            assert (await stream.__anext__())[0] == "text"
            await stream.aclose()
        finally:
            diagnostic_request_id.reset(token)
        try:
            await pool.run_turn([{"type": "text", "text": "hello"}], request_timeout=0.2)
        except AcpStdioError:
            pass
        finally:
            await pool.stop()
        decisions = [r.message for r in caplog.records if "ACP permission decision" in r.message]
        assert len(decisions) == 2
        assert "request_id=first-request" in decisions[0]
        assert "request_id=none" in decisions[1]

    @pytest.mark.asyncio
    async def test_permission_log_identifies_runner_without_request(self, tmp_path: Path, caplog):
        """A direct runner records an unassociated permission decision without agent content."""
        import logging

        runner, _ = _make_runner(tmp_path, permission_policy="allow_once")
        caplog.set_level(logging.INFO, logger="acpbox.acp_stdio")
        await runner.start()
        try:
            await runner.run_turn([{"type": "text", "text": "private-marker"}])
        finally:
            await runner.stop()
        decision = next(r.message for r in caplog.records if "ACP permission decision" in r.message)
        assert "runner_id=" in decision and "request_id=none" in decision
        assert "grant-123" not in decision and "private-marker" not in decision

    @pytest.mark.asyncio
    async def test_setter_notification_confirms_model_and_effort(self, tmp_path: Path):
        """A same-session settings update can confirm a setter with no snapshot in its reply."""
        runner, _ = _make_runner(tmp_path, "setter_update")
        await runner.start()
        try:
            result = await runner.run_turn([{"type": "text", "text": "hello"}], model_id="model-a", effort="high")
            assert result[0] == "reply session-1"
        finally:
            await runner.stop()

    @pytest.mark.parametrize("scenario", ["foreign_setter_update", "effort_changes_model"])
    @pytest.mark.asyncio
    async def test_unconfirmed_final_selection_does_not_prompt(self, tmp_path: Path, scenario: str):
        """A foreign update or later model change cannot confirm the requested selection."""
        runner, trace = _make_runner(tmp_path, scenario)
        await runner.start()
        try:
            with pytest.raises(AcpStdioError) as raised:
                await runner.run_turn([{"type": "text", "text": "hello"}], model_id="model-a", effort="high")
            assert raised.value.code == "acp_selection_unconfirmed"
            assert not any(message.get("method") == "session/prompt" for message in _read_trace(trace))
        finally:
            await runner.stop()

    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.asyncio
    async def test_prompt_permission_id_can_match_prompt_id(self, tmp_path: Path, stream: bool):
        """An agent request with the prompt ID receives a reply and does not end the turn."""
        runner, trace = _make_runner(tmp_path, "colliding_prompt")
        await runner.start()
        try:
            if stream:
                result = [event async for event in runner.run_turn_stream(
                    [{"type": "text", "text": "hello"}], request_timeout=1)]
                assert result == [("text", "reply session-1"), ("done", "end_turn")]
            else:
                result = await runner.run_turn([{"type": "text", "text": "hello"}], request_timeout=1)
                assert result[0] == "reply session-1"
        finally:
            await runner.stop()
        messages = _read_trace(trace)
        prompt = next(m for m in messages if m.get("method") == "session/prompt")
        reply = next(m for m in messages if m.get("id") == prompt["id"] and "result" in m)
        assert reply["result"] == {"outcome": {"outcome": "cancelled"}}
    @pytest.mark.asyncio
    async def test_permission_request_id_can_match_client_request_id(self, tmp_path: Path):
        """Bidirectional JSON-RPC request IDs do not make an agent request look like a response."""
        runner, trace = _make_runner(tmp_path, "colliding_request")
        await runner.start()
        try:
            result = await runner.run_turn([{"type": "text", "text": "hello"}], model_id="model-a",
                                           request_timeout=0.5)
            assert result[0] == "reply session-1"
        finally:
            await runner.stop()
        messages = _read_trace(trace)
        setter = next(message for message in messages if message.get("method") == "session/set_config_option")
        reply = next(message for message in messages if message.get("id") == setter["id"] and "result" in message)
        assert reply["result"] == {"outcome": {"outcome": "cancelled"}}
    @pytest.mark.parametrize("policy,expected", [
        ("deny", {"outcome": "cancelled"}),
        ("allow_once", {"outcome": "selected", "optionId": "grant-123"}),
    ])
    @pytest.mark.asyncio
    async def test_permission_during_model_selection_is_answered(self, tmp_path: Path, policy: str, expected: dict):
        """Permission requests while setting a model receive the configured ACP outcome."""
        runner, trace = _make_runner(tmp_path, "permission_during_set", permission_policy=policy)
        await runner.start()
        try:
            result = await runner.run_turn([{"type": "text", "text": "hello"}],
                                           model_id="model-a", request_timeout=0.5)
            assert result[0] == "reply session-1"
        finally:
            await runner.stop()
        reply = next(m for m in _read_trace(trace) if m.get("id") == "set-permission")
        assert reply["result"] == {"outcome": expected}
        RequestPermissionResponse.model_validate(reply["result"])
    @pytest.mark.asyncio
    async def test_capabilities_reflect_configured_mode(self, tmp_path: Path):
        """Capabilities reflect options available in the gateway-selected mode."""
        runner, _ = _make_runner(tmp_path, "mode_models", mode="plan")
        await runner.start()
        try:
            capabilities = await runner.get_capabilities()
        finally:
            await runner.stop()
        assert capabilities["mode"]["current"] == "plan"
        assert [item["id"] for item in capabilities["model"]["options"]] == ["model-b"]
    @pytest.mark.asyncio
    async def test_startup_discovery_keeps_pre_and_post_mode_snapshots(self, tmp_path: Path):
        runner, trace = _make_runner(tmp_path, "mode_models", mode="plan")
        await runner.start()
        try:
            before, after, outcome = await runner.discover_startup_options()
        finally:
            await runner.stop()
        assert outcome == "applied"
        assert before["mode"]["current"] != "plan"
        assert after["mode"]["current"] == "plan"
        assert [item["id"] for item in after["model"]["options"]] == ["model-b"]
        messages = _read_trace(trace)
        assert not any(m.get("method") == "session/prompt" for m in messages)
        setters = [m for m in messages if m.get("method") == "session/set_config_option"]
        assert [m["params"]["configId"] for m in setters] == ["mode-key"]

    @pytest.mark.asyncio
    async def test_startup_legacy_mode_change_does_not_reuse_stale_model_options(self, tmp_path: Path):
        runner, _ = _make_runner(tmp_path, "capabilities", mode="plan")
        await runner.start()
        try:
            before, after, outcome = await runner.discover_startup_options()
        finally:
            await runner.stop()
        assert outcome == "applied"
        assert before["model"] is not None
        assert after["model"] is None
        assert after["effort"] is None
        assert after["mode"]["current"] == "plan"

    @pytest.mark.asyncio
    async def test_startup_setter_timeout_keeps_initial_snapshot(self, tmp_path: Path):
        runner, _ = _make_runner(tmp_path, "mode_delay", mode="plan")
        await runner.start()
        try:
            before, after, outcome = await runner.discover_startup_options(timeout=0.3)
        finally:
            await runner.stop()
        assert before["mode"]["current"] == "ask"
        assert before["model"]["current"] == "model-a"
        assert after is None
        assert outcome == "acp_timeout"

    @pytest.mark.asyncio
    async def test_startup_discovery_preserves_choices_for_invalid_mode(self, tmp_path: Path):
        runner, _ = _make_runner(tmp_path, "mode_models", mode="missing")
        await runner.start()
        try:
            before, after, outcome = await runner.discover_startup_options()
        finally:
            await runner.stop()
        assert outcome == "invalid_mode"
        assert before["mode"] is not None
        assert after is None

    @pytest.mark.parametrize("scenario,expected", [
        ("mode_reject", "acp_agent_error"),
        ("mode_auth", "acp_auth_required"),
        ("mode_unconfirmed", "acp_selection_unconfirmed"),
    ])
    @pytest.mark.asyncio
    async def test_startup_mode_setter_failure_preserves_snapshot_and_restarts(
        self, tmp_path: Path, scenario: str, expected: str,
    ):
        runner, trace = _make_runner(tmp_path, scenario, mode="plan")
        await runner.start()
        try:
            before, after, outcome = await runner.discover_startup_options()
            assert before["mode"]["current"] == "ask"
            assert before["model"]["current"] == "model-a"
            assert after is None
            assert outcome == expected
            await runner.get_agent_models()
        finally:
            await runner.stop()
        messages = _read_trace(trace)
        assert sum(m.get("method") == "initialize" for m in messages) == 2
        assert not any(m.get("method") == "session/prompt" for m in messages)

    @pytest.mark.asyncio
    async def test_cancelled_startup_discovery_restarts_on_next_request(self, tmp_path: Path):
        runner, trace = _make_runner(tmp_path, "startup_delay")
        await runner.start()
        try:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(runner.discover_startup_options(), timeout=0.3)
            await runner.get_capabilities()
        finally:
            await runner.stop()
        assert sum(m.get("method") == "initialize" for m in _read_trace(trace)) == 2

    @pytest.mark.asyncio
    async def test_startup_discovery_timeout_restarts_on_next_request(self, tmp_path: Path):
        runner, trace = _make_runner(tmp_path, "startup_delay")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError) as error:
                await runner.discover_startup_options(timeout=0.3)
            assert error.value.code == "acp_timeout"
            await runner.get_capabilities()
        finally:
            await runner.stop()
        assert sum(m.get("method") == "initialize" for m in _read_trace(trace)) == 2

    @pytest.mark.parametrize("scenario,code", [("discovery_eof", "acp_eof"),
                                               ("discovery_auth", "acp_auth_required")])
    @pytest.mark.asyncio
    async def test_failed_startup_discovery_restarts_on_next_request(self, tmp_path: Path, scenario: str, code: str):
        runner, trace = _make_runner(tmp_path, scenario)
        await runner.start()
        try:
            with pytest.raises(AcpStdioError) as error:
                await runner.discover_startup_options()
            assert error.value.code == code
            await runner.get_capabilities()
        finally:
            await runner.stop()
        assert sum(m.get("method") == "initialize" for m in _read_trace(trace)) == 2
    @pytest.mark.asyncio
    async def test_router_alias_cannot_hide_selector_after_legacy_mode_change(self, tmp_path: Path):
        """A stale option state cannot make a selectable model look like a router."""
        runner, trace = _make_runner(tmp_path, "capabilities", mode="ask", router_model="bob-auto")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="router"):
                await runner.run_turn([{"type": "text", "text": "hello"}], model_id="bob-auto")
        finally:
            await runner.stop()
        assert not any(m.get("method") == "session/prompt" for m in _read_trace(trace))
    @pytest.mark.asyncio
    async def test_models_reflect_configured_mode(self, tmp_path: Path):
        """Discovery advertises the models available after the configured mode is applied."""
        runner, trace = _make_runner(tmp_path, "mode_models", mode="plan")
        await runner.start()
        try:
            assert await runner.get_agent_models() == ["model-b"]
        finally:
            await runner.stop()
        assert any(m.get("method") == "session/set_config_option" and
                   m["params"]["value"] == "plan" for m in _read_trace(trace))

    @pytest.mark.asyncio
    async def test_turn_selects_model_after_configured_mode(self, tmp_path: Path):
        """A model available only after changing mode can be selected for a turn."""
        runner, trace = _make_runner(tmp_path, "mode_models", mode="plan")
        await runner.start()
        try:
            result = await runner.run_turn([{"type": "text", "text": "hello"}], model_id="model-b")
            assert result[0] == "reply session-1"
        finally:
            await runner.stop()
        methods = [m["method"] for m in _read_trace(trace) if m.get("method")]
        assert methods == ["initialize", "session/new", "session/set_config_option",
                           "session/set_config_option", "session/prompt"]
    @pytest.mark.asyncio
    async def test_router_alias_is_advertised_and_does_not_select_llm(self, tmp_path: Path):
        """An explicitly configured router alias uses the agent's routed model."""
        runner, trace = _make_runner(tmp_path, router_model="bob-auto")
        await runner.start()
        try:
            assert await runner.get_agent_models() == ["bob-auto"]
            await runner.run_turn([{"type": "text", "text": "hello"}], model_id="bob-auto")
        finally:
            await runner.stop()
        assert not any(m.get("method") == "session/set_config_option" for m in _read_trace(trace))

    @pytest.mark.asyncio
    async def test_router_alias_does_not_hide_selectable_models(self, tmp_path: Path):
        """A router alias conflicting with an advertised selector is rejected."""
        runner, _ = _make_runner(tmp_path, "capabilities", router_model="bob-auto")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="router"):
                await runner.get_agent_models()
        finally:
            await runner.stop()
    @pytest.mark.asyncio
    async def test_foreign_session_update_does_not_authorize_model(self, tmp_path: Path):
        """An unrelated session's update cannot validate a model choice."""
        runner, trace = _make_runner(tmp_path, "foreign_update")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="model"):
                await runner.run_turn([{"type": "text", "text": "hello"}], mode_id="ask", model_id="model-a")
        finally:
            await runner.stop()
        assert not any(m.get("method") == "session/prompt" for m in _read_trace(trace))
    @pytest.mark.asyncio
    async def test_legacy_mode_update_supplies_fresh_model_options(self, tmp_path: Path):
        """A session's config update received during legacy mode selection is used."""
        runner, trace = _make_runner(tmp_path, "legacy_update")
        await runner.start()
        try:
            result = await runner.run_turn([{"type": "text", "text": "hello"}],
                                           mode_id="ask", model_id="model-a", effort="high")
            assert result[0] == "reply session-1"
        finally:
            await runner.stop()
        assert any(m.get("method") == "session/prompt" for m in _read_trace(trace))
    @pytest.mark.asyncio
    async def test_turn_selects_model_then_effort_using_updated_capabilities(self, tmp_path: Path):
        """The agent receives verified model and effort before the prompt."""
        runner, trace = _make_runner(tmp_path, "capabilities")
        await runner.start()
        try:
            await runner.run_turn([{"type": "text", "text": "hello"}], model_id="model-a", effort="high")
        finally:
            await runner.stop()
        requests = [m for m in _read_trace(trace) if m.get("method")]
        assert [m["method"] for m in requests] == ["initialize", "session/new", "session/set_config_option",
                                                   "session/set_config_option", "session/prompt"]
        assert [(m["params"]["configId"], m["params"]["value"]) for m in requests[2:4]] == [
            ("model-key", "model-a"), ("effort-key", "high")]

    @pytest.mark.asyncio
    async def test_unavailable_effort_never_sends_prompt(self, tmp_path: Path):
        """An effort removed by model selection is rejected before prompting."""
        runner, trace = _make_runner(tmp_path, "capabilities")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="effort"):
                await runner.run_turn([{"type": "text", "text": "hello"}], model_id="model-a", effort="low")
        finally:
            await runner.stop()
        assert not any(m.get("method") == "session/prompt" for m in _read_trace(trace))

    @pytest.mark.asyncio
    async def test_unconfirmed_model_never_sends_prompt(self, tmp_path: Path):
        """A successful setter without a matching current value is not accepted."""
        runner, trace = _make_runner(tmp_path, "unconfirmed")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="confirm"):
                await runner.run_turn([{"type": "text", "text": "hello"}], model_id="model-a")
        finally:
            await runner.stop()
        assert not any(m.get("method") == "session/prompt" for m in _read_trace(trace))

    @pytest.mark.asyncio
    async def test_stream_selects_model_and_effort_before_prompt(self, tmp_path: Path):
        """Streaming uses the same verified selections as non-streaming turns."""
        runner, trace = _make_runner(tmp_path, "capabilities")
        await runner.start()
        try:
            events = [event async for event in runner.run_turn_stream(
                [{"type": "text", "text": "hello"}], model_id="model-a", effort="high")]
        finally:
            await runner.stop()
        assert events[-1] == ("done", "end_turn")
        methods = [m["method"] for m in _read_trace(trace) if m.get("method")]
        assert methods == ["initialize", "session/new", "session/set_config_option",
                           "session/set_config_option", "session/prompt"]
    @pytest.mark.asyncio
    async def test_capabilities_report_models_effort_and_legacy_modes(self, tmp_path: Path):
        """A fresh session reports selectable models, effort, and legacy modes separately."""
        runner, _ = _make_runner(tmp_path, "capabilities")
        await runner.start()
        try:
            capabilities = await runner.get_capabilities()
        finally:
            await runner.stop()
        assert capabilities["model"]["current"] == "model-b"
        assert [item["id"] for item in capabilities["model"]["options"]] == ["model-a", "model-b"]
        assert capabilities["effort"]["current"] == "high"
        assert [item["id"] for item in capabilities["effort"]["options"]] == ["low", "high"]
        assert capabilities["mode"]["source"] == "legacy_modes"
        assert [item["id"] for item in capabilities["mode"]["options"]] == ["ask", "plan"]

    @pytest.mark.asyncio
    async def test_capabilities_do_not_invent_models_or_effort(self, tmp_path: Path):
        """Missing configuration options remain unavailable rather than becoming defaults."""
        runner, _ = _make_runner(tmp_path)
        await runner.start()
        try:
            capabilities = await runner.get_capabilities()
        finally:
            await runner.stop()
        assert capabilities["model"] is None
        assert capabilities["effort"] is None

    @pytest.mark.asyncio
    async def test_capabilities_prefer_mode_option_and_ignore_invalid_values(self, tmp_path: Path):
        """Modern mode configuration takes priority and malformed IDs are not advertised."""
        runner, _ = _make_runner(tmp_path, "mode_option")
        await runner.start()
        try:
            capabilities = await runner.get_capabilities()
        finally:
            await runner.stop()
        assert capabilities["mode"]["source"] == "config_options"
        assert capabilities["mode"]["current"] == "review"
        assert capabilities["mode"]["options"] == [{"id": "review", "name": "Review"}]
        assert capabilities["model"] is None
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
            assert await runner.get_agent_models() == []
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
            assert await asyncio.wait_for(runner.get_agent_models(), 5) == []
        finally:
            await runner.stop()
    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.asyncio
    async def test_timeout_restarts_runner_for_next_turn(self, tmp_path: Path, stream: bool):
        runner, _ = _make_runner(tmp_path)
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="timeout") as exc:
                if stream:
                    _ = [event async for event in runner.run_turn_stream(
                        [{"type": "text", "text": "slow"}], request_timeout=0.3)]
                else:
                    await runner.run_turn([{"type": "text", "text": "slow"}], request_timeout=0.3)
            assert exc.value.code == "acp_timeout"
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
            assert await runner.get_agent_models() == []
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

    @pytest.mark.parametrize("stream", [False, True])
    @pytest.mark.asyncio
    async def test_allow_once_without_an_offered_option_cancels(self, tmp_path: Path, stream: bool):
        runner, trace = _make_runner(tmp_path, "no_allow", permission_policy="allow_once")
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
    async def test_runner_wraps_malformed_agent_message_as_transport_error(self, tmp_path: Path):
        """Malformed JSON-RPC output is reported as an ACP transport error."""
        runner, _ = _make_runner(tmp_path, "malformed")
        await runner.start()
        try:
            with pytest.raises(AcpStdioError, match="Invalid JSON-RPC message"):
                await runner.get_agent_models()
        finally:
            await runner.stop()
