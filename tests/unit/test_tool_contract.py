"""Provider-neutral application tool call contracts."""

import pytest

from unified_ai_client import (
    ConfigurationError,
    GenerationRequest,
    Message,
    ToolCall,
    ToolDefinition,
    TextCompletionRequest,
)
from unified_ai_client.errors import ProviderError
from unified_ai_client.tool_calls import parse_application_tool_call


def test_tool_call_result_history_requires_a_matching_call_id() -> None:
    call = ToolCall(id="call-1", name="lookup", arguments={"key": "name"})
    request = GenerationRequest(
        model="fake-agent",
        tools=(ToolDefinition("lookup", {"type": "object"}),),
        messages=(
            Message("user", "Look up a value."),
            Message("assistant", None, tool_calls=(call,)),
            Message("tool", "found", tool_call_id="call-1"),
        ),
    )

    assert request.messages[-1].tool_call_id == call.id


def test_tool_result_without_pending_call_is_rejected() -> None:
    with pytest.raises(ConfigurationError, match="tool call"):
        GenerationRequest(
            model="fake-agent",
            messages=(Message("user", "Hi."), Message("tool", "orphan", tool_call_id="call-1")),
        )


def test_tool_definitions_require_unique_names_and_object_schemas() -> None:
    with pytest.raises(ConfigurationError, match="unique"):
        GenerationRequest(
            model="fake-agent",
            messages=(Message("user", "Use a tool."),),
            tools=(
                ToolDefinition("lookup", {"type": "object"}),
                ToolDefinition("lookup", {"type": "object"}),
            ),
        )


@pytest.mark.parametrize(
    "values",
    [
        {"temperature": -0.1},
        {"temperature": float("inf")},
        {"temperature": True},
        {"max_tokens": 0},
        {"max_tokens": True},
        {"stop": ""},
        {"stop": ["ok", ""]},
        {"stop": ["a", "b", "c", "d", "e"]},
    ],
)
def test_generation_request_rejects_invalid_typed_controls(values: dict[str, object]) -> None:
    with pytest.raises(ConfigurationError):
        GenerationRequest(
            model="fake-agent",
            messages=(Message("user", "Hello."),),
            **values,
        )


def test_text_completion_request_normalizes_stop_sequence() -> None:
    request = TextCompletionRequest("model", "raw prompt", stop=["END"])

    assert request.stop == ("END",)


def test_acp_tool_call_is_parsed_and_schema_validated() -> None:
    tools = (
        ToolDefinition(
            "lookup",
            {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
                "additionalProperties": False,
            },
        ),
    )

    call = parse_application_tool_call(
        '<tool_call>{"name":"lookup","arguments":{"key":"title"}}</tool_call>',
        tools,
    )

    assert call is not None
    assert call.name == "lookup"
    assert call.arguments == {"key": "title"}


@pytest.mark.parametrize(
    "text",
    [
        '<tool_call>{"name":"missing","arguments":{}}</tool_call>',
        '<tool_call>{"name":"lookup","arguments":{"key":42}}</tool_call>',
        '<tool_call>{"name":"lookup","arguments":{},"name":"lookup"}</tool_call>',
        '<tool_call>{"name":"lookup","arguments":{}',
    ],
)
def test_invalid_acp_tool_calls_are_rejected(text: str) -> None:
    tools = (
        ToolDefinition(
            "lookup",
            {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
                "additionalProperties": False,
            },
        ),
    )

    with pytest.raises(ProviderError):
        parse_application_tool_call(text, tools)
