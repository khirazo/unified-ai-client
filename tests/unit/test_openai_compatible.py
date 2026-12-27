"""OpenAI-compatible provider contracts using an in-memory HTTP transport."""

import json

import httpx
import pytest

from unified_ai_client import (
    GenerationRequest,
    JsonSchemaFormat,
    Message,
    StructuredOutputValidationError,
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
