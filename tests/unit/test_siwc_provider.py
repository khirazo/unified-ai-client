"""SIWC Responses adapter behavior with an in-memory HTTP transport."""

import json

import httpx
import pytest

from unified_ai_client import (
    AuthenticationError,
    GenerationCompleted,
    GenerationRequest,
    JsonSchemaFormat,
    Message,
    ProviderError,
    ProviderRefusalError,
    TextDelta,
    ToolCall,
    ToolDefinition,
    UnsupportedFeatureError,
)
from unified_ai_client.providers.siwc import SIWCResponsesClient


class FakeAuthenticator:
    def __init__(self) -> None:
        self.calls = 0

    def access_token(self) -> str:
        self.calls += 1
        return "private-access-token"


def _event(kind: str, **values: object) -> bytes:
    return f"data: {json.dumps({'type': kind, **values})}\n\n".encode()


def _stream(*events: bytes) -> bytes:
    return b"".join(events)


@pytest.mark.asyncio
async def test_generate_uses_non_stored_streaming_responses_contract() -> None:
    captured: dict[str, object] = {}
    auth = FakeAuthenticator()

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(
            200,
            content=_stream(
                _event("response.output_text.delta", delta="Hello"),
                _event("response.completed"),
            ),
            headers={"content-type": "text/event-stream"},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    request = GenerationRequest(
        model="account-model",
        messages=(Message("system", "Be concise."), Message("user", "Say hello.")),
    )
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        response = await client.generate(request)

    assert response.text == "Hello"
    assert auth.calls == 1
    sent = captured["request"]
    assert sent.url == "https://api.openai.com/v1/responses"
    assert sent.headers["authorization"] == "Bearer private-access-token"
    payload = json.loads(sent.content)
    assert payload["instructions"] == "Be concise."
    assert payload["input"] == [
        {"role": "user", "content": [{"type": "input_text", "text": "Say hello."}]}
    ]
    assert payload["store"] is False
    assert payload["stream"] is True


@pytest.mark.asyncio
async def test_effort_is_sent_as_responses_reasoning_configuration() -> None:
    body = SIWCResponsesClient._request_body(
        GenerationRequest(
            model="account-model",
            messages=(Message("user", "Say hello."),),
            effort="high",
        )
    )

    assert body["reasoning"] == {"effort": "high"}


@pytest.mark.asyncio
async def test_siwc_rejects_openai_request_controls_before_token_lookup() -> None:
    auth = FakeAuthenticator()
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={}))
    )
    request = GenerationRequest(
        model="account-model",
        messages=(Message("user", "Say hello."),),
        max_tokens=32,
    )
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        with pytest.raises(UnsupportedFeatureError, match="generation controls"):
            await client.generate(request)
    assert auth.calls == 0


@pytest.mark.asyncio
async def test_list_efforts_returns_static_candidates_without_authentication() -> None:
    auth = FakeAuthenticator()
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500)))
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        efforts = await client.list_efforts()

    assert efforts == ("none", "minimal", "low", "medium", "high", "xhigh", "max")
    assert auth.calls == 0


@pytest.mark.asyncio
async def test_stream_yields_text_deltas_and_completion() -> None:
    auth = FakeAuthenticator()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_stream(
                _event("response.output_text.delta", delta="one"),
                _event("response.output_text.delta", delta=" two"),
                _event("response.completed"),
            ),
            headers={"content-type": "text/event-stream"},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        events = [event async for event in client.stream(_request())]

    assert events == [TextDelta("one"), TextDelta(" two"), GenerationCompleted("completed")]


@pytest.mark.asyncio
async def test_structured_output_retries_and_returns_only_valid_json() -> None:
    calls = 0
    captured: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        captured.append(json.loads(request.content))
        output = "invalid" if calls == 1 else '{"label":"ok"}'
        return httpx.Response(
            200,
            content=_stream(
                _event("response.output_text.delta", delta=output),
                _event("response.completed"),
            ),
            headers={"content-type": "text/event-stream"},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    auth = FakeAuthenticator()
    async with SIWCResponsesClient(
        auth,
        http_client=http_client,
        json_schema_max_retries=1,
    ) as client:
        response = await client.generate(_request(schema=True))

    assert response.text == '{"label":"ok"}'
    assert calls == 2
    assert captured[0]["store"] is False
    assert captured[0]["text"]["format"]["strict"] is True
    assert "invalid" in captured[1]["input"][-1]["content"][0]["text"]


@pytest.mark.asyncio
async def test_schema_streaming_is_rejected_before_token_lookup() -> None:
    auth = FakeAuthenticator()
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200)))
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        with pytest.raises(UnsupportedFeatureError, match="streaming"):
            async for _event in client.stream(_request(schema=True)):
                pass
    assert auth.calls == 0


@pytest.mark.asyncio
async def test_application_tool_call_uses_native_responses_function_format() -> None:
    auth = FakeAuthenticator()
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            content=_stream(
                _event(
                    "response.completed",
                    response={
                        "status": "completed",
                        "output": [
                            {
                                "type": "function_call",
                                "call_id": "call-1",
                                "name": "lookup",
                                "arguments": '{"key":"title"}',
                            }
                        ],
                    },
                )
            ),
            headers={"content-type": "text/event-stream"},
        )

    tool = ToolDefinition(
        "lookup",
        {
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
            "additionalProperties": False,
        },
        "Look up a key.",
    )
    request = GenerationRequest(
        model="account-model",
        messages=(Message("user", "Use a tool."),),
        tools=(tool,),
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        response = await client.generate(request)

    payload = captured["payload"]
    assert payload["stream"] is True
    assert payload["tools"] == [
        {
            "type": "function",
            "name": "lookup",
            "description": "Look up a key.",
            "parameters": tool.parameters,
            "strict": True,
        }
    ]
    assert payload["tool_choice"] == "auto"
    assert payload["parallel_tool_calls"] is False
    assert response.tool_calls == (ToolCall("call-1", "lookup", {"key": "title"}),)
    assert response.finish_reason == "tool_calls"


@pytest.mark.asyncio
async def test_siwc_round_trips_function_call_output() -> None:
    auth = FakeAuthenticator()
    captured: dict[str, object] = {}
    tool = ToolDefinition("lookup", {"type": "object", "properties": {}, "additionalProperties": False})
    call = ToolCall("call-1", "lookup", {})
    request = GenerationRequest(
        model="account-model",
        messages=(
            Message("user", "Use a tool."),
            Message("assistant", None, tool_calls=(call,)),
            Message("tool", "result", tool_call_id=call.id),
        ),
        tools=(tool,),
        tool_choice="none",
    )

    def handler(http_request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(http_request.content)
        return httpx.Response(
            200,
            json={"status": "completed", "output": [{
                "type": "message",
                "content": [{"type": "output_text", "text": "Done."}],
            }]},
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        response = await client.generate(request)

    payload = captured["payload"]
    assert payload["tool_choice"] == "none"
    assert payload["input"] == [
        {"role": "user", "content": [{"type": "input_text", "text": "Use a tool."}]},
        {"type": "function_call", "call_id": "call-1", "name": "lookup", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call-1", "output": "result"},
    ]
    assert response.text == "Done."


@pytest.mark.asyncio
async def test_siwc_stream_rejects_application_tools_before_token_lookup() -> None:
    auth = FakeAuthenticator()
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    request = GenerationRequest(
        model="account-model",
        messages=(Message("user", "Use a tool."),),
        tools=(ToolDefinition("lookup", {"type": "object", "properties": {}, "additionalProperties": False}),),
    )
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        with pytest.raises(UnsupportedFeatureError, match="streaming"):
            async for _event in client.stream(request):
                pass
    assert auth.calls == 0


@pytest.mark.asyncio
async def test_siwc_rejects_multiple_function_calls_without_dropping_any() -> None:
    calls = [
        {"type": "function_call", "call_id": "call-1", "name": "lookup", "arguments": "{}"},
        {"type": "function_call", "call_id": "call-2", "name": "lookup", "arguments": "{}"},
    ]
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"status": "completed", "output": calls})
        )
    )
    request = GenerationRequest(
        model="account-model",
        messages=(Message("user", "Use a tool."),),
        tools=(ToolDefinition("lookup", {"type": "object", "properties": {}, "additionalProperties": False}),),
    )
    async with SIWCResponsesClient(FakeAuthenticator(), http_client=http_client) as client:
        with pytest.raises(ProviderError, match="multiple tool calls"):
            await client.generate(request)


@pytest.mark.asyncio
async def test_siwc_bad_request_exposes_safe_error_metadata_only() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": {
                    "type": "invalid_request_error",
                    "code": "unsupported_parameter",
                    "param": "tools",
                    "message": "Sensitive request detail must not be shown.",
                }
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with SIWCResponsesClient(FakeAuthenticator(), http_client=http_client) as client:
        with pytest.raises(ProviderError, match="unsupported_parameter") as exc_info:
            await client.generate(
                GenerationRequest(
                    model="test-model",
                    messages=(Message("user", "Use the test tool."),),
                    tools=(
                        ToolDefinition(
                            "lookup",
                            {"type": "object", "properties": {}, "additionalProperties": False},
                        ),
                    ),
                )
            )

    assert "parameter=tools" in str(exc_info.value)
    assert "Sensitive request detail" not in str(exc_info.value)
    assert exc_info.value.status_code == 400


@pytest.mark.asyncio
async def test_siwc_bad_request_reports_safe_shape_when_error_code_is_missing() -> None:
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                400,
                headers={"content-type": "application/json"},
                json={"error": {"message": "Sensitive request detail must not be shown."}},
            )
        )
    )
    async with SIWCResponsesClient(FakeAuthenticator(), http_client=http_client) as client:
        with pytest.raises(ProviderError) as exc_info:
            await client.generate(
                GenerationRequest(
                    model="test-model",
                    messages=(Message("user", "Use the test tool."),),
                    tools=(
                        ToolDefinition(
                            "lookup",
                            {"type": "object", "properties": {}, "additionalProperties": False},
                        ),
                    ),
                )
            )

    assert "response_format=json" in str(exc_info.value)
    assert "error_fields=message" in str(exc_info.value)
    assert "Sensitive request detail" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_siwc_bad_request_reports_safe_top_level_json_fields() -> None:
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                400,
                json={"detail": "Sensitive request detail must not be shown."},
            )
        )
    )
    async with SIWCResponsesClient(FakeAuthenticator(), http_client=http_client) as client:
        with pytest.raises(ProviderError) as exc_info:
            await client.generate(
                GenerationRequest(
                    model="test-model",
                    messages=(Message("user", "Use the test tool."),),
                    tools=(
                        ToolDefinition(
                            "lookup",
                            {"type": "object", "properties": {}, "additionalProperties": False},
                        ),
                    ),
                )
            )

    assert "top_level_fields=detail" in str(exc_info.value)
    assert "error_field_type=missing" in str(exc_info.value)
    assert "Sensitive request detail" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_siwc_rejects_tool_arguments_that_fail_the_supplied_schema() -> None:
    output = [{
        "type": "function_call",
        "call_id": "call-1",
        "name": "lookup",
        "arguments": '{"other":true}',
    }]
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"status": "completed", "output": output})
        )
    )
    request = GenerationRequest(
        model="account-model",
        messages=(Message("user", "Use a tool."),),
        tools=(
            ToolDefinition(
                "lookup",
                {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"], "additionalProperties": False},
            ),
        ),
    )
    async with SIWCResponsesClient(FakeAuthenticator(), http_client=http_client) as client:
        with pytest.raises(ProviderError, match="tool arguments that failed schema validation"):
            await client.generate(request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("events", "error_type"),
    [
        ((_event("response.incomplete"),), ProviderError),
        ((_event("response.failed"),), ProviderError),
        ((_event("error"),), ProviderError),
        ((_event("response.refusal.delta", delta="No."),), ProviderRefusalError),
    ],
)
async def test_failed_or_incomplete_response_is_not_success(
    events: tuple[bytes, ...],
    error_type: type[Exception],
) -> None:
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                content=_stream(*events),
                headers={"content-type": "text/event-stream"},
            )
        )
    )
    async with SIWCResponsesClient(FakeAuthenticator(), http_client=http_client) as client:
        with pytest.raises(error_type):
            await client.generate(_request())


@pytest.mark.asyncio
async def test_model_catalog_filters_non_display_models() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://api.openai.com/v1/models"
        return httpx.Response(
            200,
            json={
                "models": [
                    {"slug": "visible", "display_name": "Visible", "visibility": "list"},
                    {"slug": "hidden", "display_name": "Hidden", "visibility": "private"},
                ]
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with SIWCResponsesClient(FakeAuthenticator(), http_client=http_client) as client:
        models = await client.list_models()

    assert [(model.slug, model.display_name) for model in models] == [("visible", "Visible")]


@pytest.mark.asyncio
async def test_authentication_failure_is_classified_without_exposing_token() -> None:
    auth = FakeAuthenticator()
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(401, text="private body"))
    )
    async with SIWCResponsesClient(auth, http_client=http_client) as client:
        with pytest.raises(AuthenticationError) as exc_info:
            await client.generate(_request())
    assert "private" not in str(exc_info.value)
    assert "private-access-token" not in repr(client)


def _request(*, schema: bool = False) -> GenerationRequest:
    return GenerationRequest(
        model="account-model",
        messages=(Message("user", "Return a label."),),
        json_schema=(
            JsonSchemaFormat(
                "label",
                {
                    "type": "object",
                    "properties": {"label": {"type": "string"}},
                    "required": ["label"],
                    "additionalProperties": False,
                },
            )
            if schema
            else None
        ),
    )
