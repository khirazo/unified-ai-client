"""OpenAI-compatible provider contracts using an in-memory HTTP transport."""

import json

import httpx
import pytest

from unified_ai_client import (
    GenerationRequest,
    JsonSchemaFormat,
    Message,
    StructuredOutputValidationError,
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
async def test_openai_adapter_rejects_application_tools_before_http_request() -> None:
    request_started = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal request_started
        request_started = True
        return httpx.Response(200, json={})

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Use a tool."),),
        tools=(ToolDefinition("lookup", {"type": "object"}),),
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(UnsupportedFeatureError, match="tool"):
            await client.generate(request)

    assert not request_started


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
        with pytest.raises(UnsupportedFeatureError, match="tool"):
            async for _event in client.stream(request):
                pass

    assert not request_started
