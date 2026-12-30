"""OpenAI-compatible provider contracts using an in-memory HTTP transport."""

import asyncio
import json
from contextlib import aclosing

import httpx
import pytest

from unified_ai_client import (
    GenerationRequest,
    JsonSchemaFormat,
    Message,
    ProviderError,
    StructuredOutputValidationError,
    TextCompletionRequest,
    TextDelta,
    GenerationCompleted,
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


def test_openai_compatible_client_rejects_invalid_effort_field() -> None:
    with pytest.raises(ValueError, match="effort_field"):
        OpenAICompatibleClient(
            "https://provider.example/v1",
            effort_field="reasoning",  # type: ignore[arg-type]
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
async def test_openai_adapter_sends_configured_effort_field() -> None:
    request_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        request_body.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Hello."}, "finish_reason": "stop"}]},
        )

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Say hello."),),
        effort="high",
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient(
        "https://provider.example/v1",
        effort_field="reasoning_effort",
        http_client=http_client,
    ) as client:
        await client.generate(request)

    assert request_body["reasoning_effort"] == "high"
    assert "effort" not in request_body


@pytest.mark.asyncio
async def test_openai_adapter_reports_effort_rejection_without_retrying() -> None:
    request_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request_bodies.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "Unsupported effort value."}})

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Say hello."),),
        effort="xhigh",
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient(
        "https://provider.example/v1",
        effort_field="reasoning_effort",
        http_client=http_client,
    ) as client:
        with pytest.raises(ProviderError, match="HTTP 400") as exc_info:
            await client.generate(request)

    assert exc_info.value.status_code == 400
    assert request_bodies == [{
        "model": "test-model",
        "messages": [{"role": "user", "content": "Say hello."}],
        "stream": False,
        "reasoning_effort": "xhigh",
    }]


@pytest.mark.asyncio
async def test_openai_adapter_requires_effort_field_when_effort_is_selected() -> None:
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
        with pytest.raises(UnsupportedFeatureError, match="effort_field"):
            await client.generate(request)

    assert not request_started


@pytest.mark.asyncio
async def test_list_effort_candidates_reads_lm_studio_model_reasoning_options() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/models"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "key": "model-a",
                        "capabilities": {
                            "reasoning": {
                                "allowed_options": ["off", "low", "high"],
                                "default": "low",
                            }
                        },
                    }
                ]
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("http://localhost:1234/v1", http_client=http_client) as client:
        candidates = await client.list_effort_candidates("model-a")

    assert candidates.values == ("off", "low", "high")
    assert candidates.source == "lm_studio"


@pytest.mark.asyncio
async def test_list_effort_candidates_falls_back_when_lm_studio_endpoint_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/models"
        return httpx.Response(404, json={"error": "not found"})

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        candidates = await client.list_effort_candidates("model-a")

    assert candidates.values == ("none", "minimal", "low", "medium", "high", "xhigh", "max")
    assert candidates.source == "fallback"


@pytest.mark.asyncio
async def test_list_effort_candidates_falls_back_when_lm_studio_options_are_empty() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/models"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "key": "model-a",
                        "capabilities": {"reasoning": {"allowed_options": []}},
                    }
                ]
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("http://localhost:1234/v1", http_client=http_client) as client:
        candidates = await client.list_effort_candidates("model-a")

    assert candidates.values == ("none", "minimal", "low", "medium", "high", "xhigh", "max")
    assert candidates.source == "fallback"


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


@pytest.mark.asyncio
async def test_chat_completion_sends_typed_request_controls() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]},
        )

    request = GenerationRequest(
        model="test-model",
        messages=(Message("user", "Say ok."),),
        temperature=0.2,
        max_tokens=20,
        stop=["END", "DONE"],
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        response = await client.generate(request)

    assert response.text == "ok"
    assert captured["temperature"] == 0.2
    assert captured["max_tokens"] == 20
    assert captured["stop"] == ["END", "DONE"]
    assert request.stop == ("END", "DONE")


@pytest.mark.asyncio
async def test_text_completion_posts_raw_prompt_and_parses_text_choice() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/completions"
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"text": "translated", "finish_reason": "stop"}]},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    request = TextCompletionRequest(
        "plamo-model", "RAW PROMPT", temperature=0.3, max_tokens=99, stop=("###",)
    )
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        response = await client.complete_text(request)

    assert response.text == "translated"
    assert captured == {
        "model": "plamo-model",
        "prompt": "RAW PROMPT",
        "stream": False,
        "temperature": 0.3,
        "max_tokens": 99,
        "stop": ["###"],
    }


@pytest.mark.asyncio
async def test_text_completion_stream_yields_text_and_completion() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=(
                'data: {"choices":[{"text":"first","finish_reason":null}]}\n\n'
                'data: {"choices":[{"text":" second","finish_reason":"stop"}]}\n\n'
                "data: [DONE]\n\n"
            ),
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        events = [
            event
            async for event in client.stream_text(TextCompletionRequest("model", "prompt"))
        ]

    assert events == [TextDelta("first"), TextDelta(" second"), GenerationCompleted("stop")]
    assert captured["prompt"] == "prompt"
    assert captured["stream"] is True


@pytest.mark.asyncio
async def test_text_completion_rejects_malformed_response_shape() -> None:
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"choices": [{}]}))
    )
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        with pytest.raises(ProviderError, match="invalid text completion"):
            await client.complete_text(TextCompletionRequest("model", "prompt"))


@pytest.mark.asyncio
async def test_closing_text_completion_stream_closes_http_response() -> None:
    class BlockingStream(httpx.AsyncByteStream):
        def __init__(self) -> None:
            self.closed = False

        async def __aiter__(self):
            yield b'data: {"choices":[{"text":"partial","finish_reason":null}]}\n\n'
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            self.closed = True

    stream = BlockingStream()
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, stream=stream))
    )
    async with OpenAICompatibleClient("https://provider.example/v1", http_client=http_client) as client:
        events = client.stream_text(TextCompletionRequest("model", "prompt"))
        async with aclosing(events):
            assert await anext(events) == TextDelta("partial")

    assert stream.closed
