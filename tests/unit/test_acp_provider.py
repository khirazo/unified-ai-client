"""ACP provider behavior using a fake subprocess agent."""

import json
import os
import sys
from contextlib import aclosing
from pathlib import Path
import asyncio

import pytest

from unified_ai_client import (
    ConfigurationError,
    GenerationRequest,
    GenerationCompleted,
    JsonSchemaFormat,
    Message,
    StructuredOutputValidationError,
    ProviderError,
    ToolDefinition,
    ToolCall,
    TextDelta,
    UnsupportedFeatureError,
)
from unified_ai_client.providers.acp import (
    AcpClient,
    AcpPermissionPolicy,
    _ClientCallbacks,
    _finish_cleanup,
)


@pytest.mark.asyncio
async def test_structured_output_repair_uses_one_acp_session(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Return a ready label."),),
        json_schema=JsonSchemaFormat(
            name="label",
            schema={
                "type": "object",
                "properties": {"label": {"type": "string"}},
                "required": ["label"],
            },
        ),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        response = await client.generate(request)

    assert response.text == '{"label":"ready"}'
    messages = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    sessions = [message for message in messages if message.get("method") == "session/new"]
    prompts = [message for message in messages if message.get("method") == "session/prompt"]
    assert len(sessions) == 1
    assert len(prompts) == 2
    assert {message["params"]["sessionId"] for message in prompts} == {"fake-session-1"}
    assert "did not satisfy the requested JSON Schema" in prompts[1]["params"]["prompt"][0]["text"]


@pytest.mark.asyncio
async def test_structured_output_repair_fails_after_configured_acp_attempts(
    tmp_path: Path,
) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Return a ready label."),),
        json_schema=JsonSchemaFormat(name="label", schema={"type": "object"}),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_ALWAYS_INVALID": "1",
        },
        json_schema_max_retries=1,
    ) as client:
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            await client.generate(request)

    assert exc_info.value.attempts == 2
    messages = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert sum(message.get("method") == "session/new" for message in messages) == 1
    assert sum(message.get("method") == "session/prompt" for message in messages) == 2


@pytest.mark.asyncio
async def test_acp_stream_yields_text_deltas_and_completion(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Say hello."),),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_STREAM": "1",
        },
    ) as client:
        events = [event async for event in client.stream(request)]

    assert events == [TextDelta("hello"), TextDelta(" world"), GenerationCompleted("end_turn")]


@pytest.mark.asyncio
async def test_acp_stream_rejects_schema_requests_before_launch(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Return JSON."),),
        json_schema=JsonSchemaFormat(name="object", schema={"type": "object"}),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        with pytest.raises(UnsupportedFeatureError, match="streaming"):
            async for _event in client.stream(request):
                pass

    assert not trace_path.exists()


@pytest.mark.asyncio
async def test_acp_rejects_unavailable_effort_without_prompting(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Say hello."),),
        effort="high",
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        with pytest.raises(UnsupportedFeatureError, match="effort options"):
            await client.generate(request)

    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert [item["method"] for item in trace] == ["initialize", "session/new"]


@pytest.mark.asyncio
async def test_acp_rejects_openai_request_controls_before_launch(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Say hello."),),
        temperature=0.5,
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        with pytest.raises(UnsupportedFeatureError, match="request controls"):
            await client.generate(request)

    assert not trace_path.exists()


@pytest.mark.asyncio
async def test_acp_applies_profile_mode_model_and_request_effort_before_prompt(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_selection_agent.py"
    request = GenerationRequest(
        model="model-b",
        messages=(Message("user", "Say hello."),),
        effort="high",
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
        mode="ask",
    ) as client:
        response = await client.generate(request)

    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    methods = [item["method"] for item in trace]
    assert methods == [
        "initialize",
        "session/new",
        "session/set_config_option",
        "session/set_config_option",
        "session/set_config_option",
        "session/prompt",
    ]
    assert [item["params"].get("value") for item in trace[2:5]] == ["ask", "model-b", "high"]
    assert response.text == "selected"


@pytest.mark.asyncio
async def test_acp_router_alias_rejects_advertised_model_selector_before_prompt(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_selection_agent.py"
    request = GenerationRequest(
        model="router",
        messages=(Message("user", "Say hello."),),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
        router_model="router",
    ) as client:
        with pytest.raises(ConfigurationError, match="router_model conflicts"):
            await client.generate(request)

    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert [item["method"] for item in trace] == ["initialize", "session/new"]


@pytest.mark.asyncio
async def test_acp_legacy_mode_selection_is_confirmed_before_other_options(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_selection_agent.py"
    request = GenerationRequest(
        model="model-b",
        messages=(Message("user", "Say hello."),),
        effort="high",
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path), "FAKE_ACP_LEGACY_MODE": "1"},
        mode="ask",
    ) as client:
        response = await client.generate(request)

    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    methods = [item["method"] for item in trace]
    assert methods == [
        "initialize",
        "session/new",
        "session/set_mode",
        "session/set_config_option",
        "session/set_config_option",
        "session/prompt",
    ]
    assert response.text == "selected"


@pytest.mark.asyncio
async def test_acp_discovery_lists_models_without_prompting(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        models = await client.list_models()

    assert [(item.value, item.display_name) for item in models] == [("fake-agent", "Fake Agent")]
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert [item["method"] for item in trace] == ["initialize", "session/new"]


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows command launcher behavior")
async def test_acp_discovery_launches_windows_cmd_launcher(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    launcher_directory = tmp_path / "fake tools"
    launcher_directory.mkdir()
    launcher = launcher_directory / "npx.cmd"
    launcher.write_text(
        f'@echo off\r\n"{sys.executable}" "{fake_agent}" %*\r\n',
        encoding="utf-8",
    )
    env = {
        "PATH": os.pathsep.join((str(launcher_directory), os.environ.get("PATH", ""))),
        "FAKE_ACP_TRACE": str(trace_path),
    }

    async with AcpClient(["npx", "-y", "fake-agent"], cwd=tmp_path, env=env) as client:
        models = await client.list_models()

    assert [(item.value, item.display_name) for item in models] == [("fake-agent", "Fake Agent")]


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows subprocess pipe cleanup")
async def test_acp_discovery_drains_agent_output_during_shutdown(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    exit_marker = tmp_path / "agent-finished.txt"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_EXIT_BULK": "1",
            "FAKE_ACP_EXIT_MARKER": str(exit_marker),
        },
    ) as client:
        await client.list_models()

    assert exit_marker.read_text(encoding="utf-8") == "finished"


@pytest.mark.asyncio
async def test_closing_acp_stream_cancels_the_active_prompt(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Say hello."),),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_STREAM": "1",
            "FAKE_ACP_STREAM_DELAY": "1",
        },
    ) as client:
        stream = client.stream(request)
        async with aclosing(stream):
            first_event = await anext(stream)

    assert first_event == TextDelta("hello")


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object behavior")
async def test_closing_acp_stream_terminates_agent_descendants(tmp_path: Path) -> None:
    marker_path = tmp_path / "child-survived.txt"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_descendant_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Start."),),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_CHILD_MARKER": str(marker_path)},
    ) as client:
        stream = client.stream(request)
        async with aclosing(stream):
            assert await anext(stream) == TextDelta("started")

    await asyncio.sleep(1.0)
    assert not marker_path.exists()


@pytest.mark.asyncio
async def test_acp_returns_validated_tool_call_without_executing_it(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Look up the title."),),
        tools=(
            ToolDefinition(
                "lookup",
                {
                    "type": "object",
                    "properties": {"key": {"type": "string"}},
                    "required": ["key"],
                    "additionalProperties": False,
                },
                "Look up a value.",
            ),
        ),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_TOOL_CALL": "1",
        },
    ) as client:
        response = await client.generate(request)

    assert response.text == ""
    assert response.finish_reason == "tool_calls"
    assert len(response.tool_calls) == 1
    call = response.tool_calls[0]
    assert isinstance(call, ToolCall)
    assert call.name == "lookup"
    assert call.arguments == {"key": "title"}
    assert [message.role for message in request.messages] == ["user"]


@pytest.mark.asyncio
async def test_acp_tool_result_can_be_sent_in_followup_generation(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    tool = ToolDefinition("lookup", {"type": "object"})
    call = ToolCall("call-1", "lookup", {"key": "title"})
    request = GenerationRequest(
        model="fake-agent",
        messages=(
            Message("user", "Look up the title."),
            Message("assistant", None, tool_calls=(call,)),
            Message("tool", "The title is Example.", tool_call_id=call.id),
        ),
        tools=(tool,),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        response = await client.generate(request)

    assert response.tool_calls == ()
    assert response.text == "invalid json"
    messages = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    prompt = next(message for message in messages if message.get("method") == "session/prompt")
    prompt_text = prompt["params"]["prompt"][0]["text"]
    assert "call-1" in prompt_text
    assert "The title is Example." in prompt_text


@pytest.mark.asyncio
async def test_acp_rejects_tool_call_when_tool_choice_is_none(tmp_path: Path) -> None:
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Answer normally."),),
        tools=(ToolDefinition("lookup", {"type": "object"}),),
        tool_choice="none",
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(tmp_path / "acp-trace.jsonl"),
            "FAKE_ACP_TOOL_CALL": "1",
        },
    ) as client:
        with pytest.raises(ProviderError, match="tool_choice"):
            await client.generate(request)


@pytest.mark.asyncio
async def test_acp_stream_rejects_tool_requests_before_launch(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(
        model="fake-agent",
        messages=(Message("user", "Use a tool."),),
        tools=(ToolDefinition("lookup", {"type": "object"}),),
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        with pytest.raises(UnsupportedFeatureError, match="streaming"):
            async for _event in client.stream(request):
                pass

    assert not trace_path.exists()


@pytest.mark.asyncio
async def test_acp_worker_reuses_connection_and_opens_fresh_session_per_generation(
    tmp_path: Path,
) -> None:
    trace_path = tmp_path / "acp-worker-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(model="fake-agent", messages=(Message("user", "Independent."),))

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        async with client.open_worker() as worker:
            first, second = await asyncio.gather(worker.generate(request), worker.generate(request))

    assert (first.text, second.text) == ("invalid json", '{"label":"ready"}')
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert sum(item.get("method") == "initialize" for item in trace) == 1
    sessions = [item for item in trace if item.get("method") == "session/new"]
    prompts = [item for item in trace if item.get("method") == "session/prompt"]
    assert len(sessions) == len(prompts) == 2
    assert len({item["params"]["sessionId"] for item in prompts}) == 2


@pytest.mark.asyncio
async def test_acp_worker_timeout_closes_worker_without_unhandled_prompt_task(
    tmp_path: Path,
) -> None:
    trace_path = tmp_path / "acp-worker-timeout-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(model="fake-agent", messages=(Message("user", "Wait."),))
    loop = asyncio.get_running_loop()
    loop_errors: list[dict[str, object]] = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
    try:
        async with AcpClient(
            [sys.executable, str(fake_agent)],
            cwd=tmp_path,
            env={
                "FAKE_ACP_TRACE": str(trace_path),
                "FAKE_ACP_PROMPT_DELAY": "5",
            },
            timeout_seconds=0.2,
        ) as client:
            async with client.open_worker() as worker:
                with pytest.raises(ProviderError, match="timed out"):
                    await worker.generate(request)
                with pytest.raises(ConfigurationError, match="closed or unusable"):
                    await worker.generate(request)
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous_handler)

    assert not loop_errors


@pytest.mark.asyncio
async def test_acp_worker_discovery_reuses_connection_and_opens_fresh_sessions(
    tmp_path: Path,
) -> None:
    trace_path = tmp_path / "acp-worker-discovery-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_selection_agent.py"
    request = GenerationRequest(model="model-a", messages=(Message("user", "Use it."),))

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path)},
    ) as client:
        async with client.open_worker() as worker:
            discovery, response = await asyncio.gather(worker.discover(), worker.generate(request))

    assert discovery.models is not None
    assert [item.value for item in discovery.models] == ["model-a", "model-b"]
    assert discovery.modes is not None
    assert [item.value for item in discovery.modes] == ["code", "ask"]
    assert discovery.efforts is not None
    assert [item.value for item in discovery.efforts] == ["low", "high"]
    assert response.text == "selected"
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert sum(item.get("method") == "initialize" for item in trace) == 1
    sessions = [item for item in trace if item.get("method") == "session/new"]
    prompts = [item for item in trace if item.get("method") == "session/prompt"]
    assert len(sessions) == 2
    assert len(prompts) == 1


@pytest.mark.asyncio
async def test_acp_client_close_cancels_active_worker_operation(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-worker-close-active-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(model="fake-agent", messages=(Message("user", "Wait."),))

    client = AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_PROMPT_DELAY": "5",
        },
        timeout_seconds=30,
    )
    await client.__aenter__()
    worker = client.open_worker()
    await worker.__aenter__()
    operation = asyncio.create_task(
        worker.generate(request),
        name="active-acp-worker-generation",
    )
    for _ in range(100):
        if trace_path.exists() and any(
            json.loads(line).get("method") == "session/prompt"
            for line in trace_path.read_text(encoding="utf-8").splitlines()
        ):
            break
        await asyncio.sleep(0.01)

    await client.aclose()

    with pytest.raises(asyncio.CancelledError):
        await operation
    assert worker._closed


@pytest.mark.asyncio
async def test_acp_cleanup_finishes_after_repeated_cancellation() -> None:
    cleanup_started = asyncio.Event()
    allow_cleanup_to_finish = asyncio.Event()
    cleanup_finished = asyncio.Event()

    async def cleanup() -> None:
        cleanup_started.set()
        await allow_cleanup_to_finish.wait()
        cleanup_finished.set()

    operation = asyncio.create_task(_finish_cleanup(cleanup()))
    await cleanup_started.wait()
    operation.cancel()
    await asyncio.sleep(0)
    operation.cancel()
    await asyncio.sleep(0)
    assert not cleanup_finished.is_set()

    allow_cleanup_to_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert cleanup_finished.is_set()


@pytest.mark.asyncio
async def test_acp_client_close_closes_unclosed_worker(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-worker-trace.jsonl"
    exit_marker = tmp_path / "agent-exited.txt"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_EXIT_BULK": "1",
            "FAKE_ACP_EXIT_MARKER": str(exit_marker),
        },
    ) as client:
        worker = client.open_worker()
        await worker.__aenter__()

    assert exit_marker.read_text(encoding="utf-8") == "finished"


@pytest.mark.asyncio
async def test_acp_permission_policy_selects_only_advertised_allow_once_option() -> None:
    allow_once = type("Option", (), {"kind": "allow_once", "option_id": "once"})()
    allow_always = type("Option", (), {"kind": "allow_always", "option_id": "always"})()

    denied = await _ClientCallbacks(AcpPermissionPolicy.DENY).request_permission(
        [allow_once], "session", object()
    )
    allowed = await _ClientCallbacks(AcpPermissionPolicy.ALLOW_ONCE).request_permission(
        [allow_always, allow_once], "session", object()
    )
    cancelled = await _ClientCallbacks(AcpPermissionPolicy.ALLOW_ONCE).request_permission(
        [allow_always], "session", object()
    )

    assert denied.outcome.outcome == "cancelled"
    assert allowed.outcome.outcome == "selected"
    assert allowed.outcome.option_id == "once"
    assert cancelled.outcome.outcome == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("policy", "option_kind", "expected_outcome"),
    [
        (AcpPermissionPolicy.DENY, "allow_once", "cancelled"),
        (AcpPermissionPolicy.ALLOW_ONCE, "allow_once", "selected"),
        (AcpPermissionPolicy.ALLOW_ONCE, "allow_always", "cancelled"),
    ],
)
async def test_acp_client_applies_permission_policy_to_agent_request(
    tmp_path: Path,
    policy: AcpPermissionPolicy,
    option_kind: str,
    expected_outcome: str,
) -> None:
    trace_path = tmp_path / "acp-permission-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_permission_agent.py"
    request = GenerationRequest(
        model="fake-agent", messages=(Message("user", "Check permission."),)
    )

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_PERMISSION_KIND": option_kind,
        },
        permission_policy=policy,
    ) as client:
        response = await client.generate(request)

    assert response.text == "permission handled"
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    permission_response = next(item for item in trace if item.get("id") == 100)
    assert permission_response["result"]["outcome"]["outcome"] == expected_outcome
    if expected_outcome == "selected":
        assert permission_response["result"]["outcome"]["optionId"] == "permission-once"


@pytest.mark.asyncio
async def test_acp_worker_serializes_stream_turns_on_one_connection(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-worker-stream-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(model="fake-agent", messages=(Message("user", "Stream."),))

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={"FAKE_ACP_TRACE": str(trace_path), "FAKE_ACP_STREAM": "1"},
    ) as client:
        async with client.open_worker() as worker:
            first = [event async for event in worker.stream(request)]
            second = [event async for event in worker.stream(request)]

    assert first == second == [TextDelta("hello"), TextDelta(" world"), GenerationCompleted("end_turn")]
    trace = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert sum(item.get("method") == "initialize" for item in trace) == 1
    assert sum(item.get("method") == "session/new" for item in trace) == 2


@pytest.mark.asyncio
async def test_closing_interrupted_worker_stream_closes_worker(tmp_path: Path) -> None:
    trace_path = tmp_path / "acp-worker-stream-trace.jsonl"
    fake_agent = Path(__file__).parents[1] / "fakes" / "acp_json_repair_agent.py"
    request = GenerationRequest(model="fake-agent", messages=(Message("user", "Stream."),))

    async with AcpClient(
        [sys.executable, str(fake_agent)],
        cwd=tmp_path,
        env={
            "FAKE_ACP_TRACE": str(trace_path),
            "FAKE_ACP_STREAM": "1",
            "FAKE_ACP_STREAM_DELAY": "1",
        },
    ) as client:
        async with client.open_worker() as worker:
            stream = worker.stream(request)
            async with aclosing(stream):
                assert await anext(stream) == TextDelta("hello")
            with pytest.raises(ConfigurationError, match="closed or unusable"):
                await worker.generate(request)
