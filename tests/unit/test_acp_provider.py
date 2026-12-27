"""ACP provider behavior using a fake subprocess agent."""

import json
import sys
from contextlib import aclosing
from pathlib import Path
import asyncio

import pytest

from unified_ai_client import (
    GenerationRequest,
    GenerationCompleted,
    JsonSchemaFormat,
    Message,
    StructuredOutputValidationError,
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
