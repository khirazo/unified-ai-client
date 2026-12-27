"""ACP provider behavior using a fake subprocess agent."""

import json
import sys
from pathlib import Path

import pytest

from unified_ai_client import (
    GenerationRequest,
    JsonSchemaFormat,
    Message,
    StructuredOutputValidationError,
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
