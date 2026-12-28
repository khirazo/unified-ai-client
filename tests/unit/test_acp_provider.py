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
from unified_ai_client.providers.acp import AcpClient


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
