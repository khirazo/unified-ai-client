"""OpenAI-compatible provider contracts using an in-memory HTTP transport."""

import json

import httpx
import pytest

from unified_ai_client import (
    GenerationRequest,
    JsonSchemaFormat,
    Message,
    ProviderError,
    StructuredOutputValidationError,
    ToolCall,
    ToolDefinition,
    UnsupportedFeatureError,
)
from unified_ai_client.providers import OpenAICompatibleClient


def _request() -> GenerationRequest:
    return GenerationRequest(
        model="test-model",
        messages=(Message("user", "Return a label."),),
        json_schema=JsonSchemaFormat(
            name="label",
            schema={
                "type": "object",
                "properties": {"label": {"type": "string"}},
                "required": ["label"],
                "additionalProperties": False,
            },
        ),
    )


@pytest.mark.asyncio
async def test_list_models_reads_openai_catalog_ids() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json={"data": [{"id": "model-a", "owned_by": "local"}, {"id": "model-b"}]},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient(
        "https://provider.example/v1", http_client=http_client
    ) as client:
        models = await client.list_models()

    assert [(model.model_id, model.owned_by) for model in models] == [
        ("model-a", "local"),
        ("model-b", None),
    ]


@pytest.mark.asyncio
async def test_bad_request_error_suggests_checking_configured_model() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": "The model does not exist"}},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(ProviderError, match="list models") as exc_info:
            await client.generate(
                GenerationRequest(
                    model="misspelled-model",
                    messages=(Message("user", "Hello."),),
                )
            )

    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_generate_validates_json_schema_response_and_sends_strict_format() -> None:
    request_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        request_body.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"label":"ready"}'}, "finish_reason": "stop"}]},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        response = await client.generate(_request())

    assert response.text == '{"label":"ready"}'
    response_format = request_body["response_format"]
    assert response_format["json_schema"]["strict"] is True


@pytest.mark.asyncio
async def test_generate_rejects_schema_invalid_provider_response() -> None:
    secret_value = "private-response-value"
    request_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request_bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"label":"private-response-value","extra":true}'}, "finish_reason": "stop"}
                ]
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            await client.generate(_request())

    assert secret_value not in str(exc_info.value)
    assert all(secret_value not in issue for issue in exc_info.value.issues)
    assert exc_info.value.attempts == 3
    assert len(request_bodies) == 3
    retry_messages = request_bodies[1]["messages"]
    assert retry_messages[-2] == {
        "role": "assistant",
        "content": '{"label":"private-response-value","extra":true}',
    }
    assert "additionalProperties" in retry_messages[-1]["content"]


@pytest.mark.asyncio
async def test_generate_uses_configured_json_schema_retry_limit() -> None:
    call_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "invalid"}, "finish_reason": "stop"}]},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient(
        "https://provider.example/v1",
        http_client=http_client,
        json_schema_max_retries=0,
    ) as client:
        with pytest.raises(StructuredOutputValidationError) as exc_info:
            await client.generate(_request())

    assert call_count == 1
    assert exc_info.value.attempts == 1


def test_openai_compatible_client_rejects_invalid_json_schema_retry_limit() -> None:
    with pytest.raises(ValueError, match="json_schema_max_retries"):
        OpenAICompatibleClient(
            "https://provider.example/v1",
            json_schema_max_retries=11,
        )


@pytest.mark.asyncio
async def test_stream_rejects_schema_request_before_opening_http_request() -> None:
    request_started = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_started
        request_started = True
        return httpx.Response(200, text="")

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(UnsupportedFeatureError, match="not supported in streaming mode"):
            async for _ in client.stream(_request()):
                pass

    assert not request_started


@pytest.mark.asyncio
async def test_openai_adapter_rejects_common_effort_before_http_request() -> None:
    request_started = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_started
        request_started = True
        return httpx.Response(200, json={})

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Say hello."),),
        effort="high",
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(UnsupportedFeatureError, match="common effort"):
            await client.generate(request)

    assert not request_started


@pytest.mark.asyncio
async def test_openai_adapter_sends_tools_and_returns_validated_tool_call() -> None:
    request_body: dict[str, object] = {}

    def handler(_request: httpx.Request) -> httpx.Response:
        request_body.update(json.loads(_request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "lookup",
                                        "arguments": '{"key":"title"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Use a tool."),),
        tools=(
            ToolDefinition(
                "lookup",
                {
                    "type": "object",
                    "properties": {"key": {"type": "string"}},
                    "required": ["key"],
                    "additionalProperties": False,
                },
                "Look up a key.",
            ),
        ),
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        response = await client.generate(request)

    assert response.text == ""
    assert response.finish_reason == "tool_calls"
    assert response.tool_calls == (ToolCall("call-1", "lookup", {"key": "title"}),)
    assert request_body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "lookup",
                "description": "Look up a key.",
                "parameters": request.tools[0].parameters,
            },
        }
    ]
    assert request_body["tool_choice"] == "auto"
    assert request_body["parallel_tool_calls"] is False


@pytest.mark.asyncio
async def test_openai_adapter_round_trips_application_tool_result() -> None:
    tool = ToolDefinition("lookup", {"type": "object", "properties": {}, "additionalProperties": False})
    call = ToolCall("call-1", "lookup", {})
    request_body: dict[str, object] = {}

    def handler(_request: httpx.Request) -> httpx.Response:
        request_body.update(json.loads(_request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Done."}, "finish_reason": "stop"}]},
        )

    request = GenerationRequest(
        model="test-model",
        messages=(
            Message("user", "Use a tool."),
            Message("assistant", None, tool_calls=(call,)),
            Message("tool", "result", tool_call_id=call.id),
        ),
        tools=(tool,),
        tool_choice="none",
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        response = await client.generate(request)

    assert response.text == "Done."
    messages = request_body["messages"]
    assert messages[-2] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "lookup", "arguments": "{}"},
            }
        ],
    }
    assert messages[-1] == {"role": "tool", "tool_call_id": "call-1", "content": "result"}
    assert request_body["tool_choice"] == "none"


@pytest.mark.asyncio
async def test_openai_stream_rejects_application_tools_before_http_request() -> None:
    request_started = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_started
        request_started = True
        return httpx.Response(200, text="")

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Use a tool."),),
        tools=(ToolDefinition("lookup", {"type": "object"}),),
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(UnsupportedFeatureError, match="streaming"):
            async for _event in client.stream(request):
                pass

    assert not request_started


@pytest.mark.asyncio
async def test_openai_adapter_rejects_multiple_tool_calls_without_dropping_any() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {"id": "call-1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}},
                                {"id": "call-2", "type": "function", "function": {"name": "lookup", "arguments": "{}"}},
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Use a tool."),),
        tools=(ToolDefinition("lookup", {"type": "object", "properties": {}, "additionalProperties": False}),),
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(ProviderError, match="multiple tool calls"):
            await client.generate(request)


@pytest.mark.asyncio
async def test_openai_adapter_rejects_invalid_tool_arguments() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {"id": "call-1", "type": "function", "function": {"name": "lookup", "arguments": '{"extra":true}'}}
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Use a tool."),),
        tools=(
            ToolDefinition(
                "lookup",
                {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"], "additionalProperties": False},
            ),
        ),
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(ProviderError, match="tool arguments that failed schema validation"):
            await client.generate(request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "arguments"),
    [("unknown", "{}"), ("lookup", "{"), ("lookup", '{"key":"a","key":"b"}')],
)
async def test_openai_adapter_rejects_unknown_or_malformed_native_tool_calls(
    name: str,
    arguments: str,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {"id": "call-1", "type": "function", "function": {"name": name, "arguments": arguments}}
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Use a tool."),),
        tools=(ToolDefinition("lookup", {"type": "object", "properties": {}, "additionalProperties": False}),),
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(ProviderError, match="tool"):
            await client.generate(request)
