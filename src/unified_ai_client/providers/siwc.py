"""OpenAI Responses API access using a Sign in with ChatGPT credential."""

import asyncio
import json
import math
import os
import re
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from typing import Protocol

import httpx

from unified_ai_client.errors import (
    AuthenticationError,
    ConfigurationError,
    ProviderError,
    ProviderRefusalError,
    UnsupportedFeatureError,
)
from unified_ai_client.models import (
    GenerationCompleted,
    GenerationRequest,
    GenerationResponse,
    Message,
    TextDelta,
)
from unified_ai_client.structured_retry import (
    generate_with_json_schema_repair,
    validate_repair_limit,
)
from unified_ai_client.tool_calls import parse_native_tool_call

_API_ROOT = "https://api.openai.com/v1"
_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


class AccessTokenProvider(Protocol):
    """Provide a current access token from the selected SIWC account."""

    def access_token(self) -> str: ...


@dataclass(frozen=True, slots=True)
class SIWCModel:
    """A model visible to the selected ChatGPT account."""

    slug: str
    display_name: str


class SIWCResponsesClient:
    """Generate text through the public Responses API with SIWC credentials."""

    def __init__(
        self,
        authenticator: AccessTokenProvider,
        *,
        timeout_seconds: float = 120.0,
        http_client: httpx.AsyncClient | None = None,
        json_schema_max_retries: int = 2,
    ) -> None:
        if timeout_seconds <= 0 or not math.isfinite(timeout_seconds):
            raise ConfigurationError("timeout_seconds must be a finite positive number.")
        validate_repair_limit(json_schema_max_retries, setting_name="json_schema_max_retries")
        self._authenticator = authenticator
        self._timeout_seconds = timeout_seconds
        self._json_schema_max_retries = json_schema_max_retries
        self._http_client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            trust_env=True,
        )
        self._owns_http_client = http_client is None
        self._closed = False

    def __repr__(self) -> str:
        return "SIWCResponsesClient()"

    async def __aenter__(self) -> "SIWCResponsesClient":
        self._ensure_open()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the HTTP client when this adapter created it."""
        if self._closed:
            return
        self._closed = True
        if self._owns_http_client:
            await self._http_client.aclose()

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        """Collect a non-stored streaming Responses request to explicit completion."""
        self._ensure_open()
        self._ensure_request_supported(request)
        return await generate_with_json_schema_repair(
            request,
            self._generate_once,
            max_retries=self._json_schema_max_retries,
        )

    async def stream(
        self,
        request: GenerationRequest,
    ) -> AsyncGenerator[TextDelta | GenerationCompleted, None]:
        """Yield Responses text deltas and completion for unconstrained requests."""
        self._ensure_open()
        self._ensure_request_supported(request)
        if request.tools or any(message.role == "tool" or message.tool_calls for message in request.messages):
            raise UnsupportedFeatureError("SIWC application tool calls are not supported in streaming mode.")
        if request.json_schema is not None:
            raise UnsupportedFeatureError(
                "JSON Schema-constrained SIWC requests are not supported in streaming mode."
            )
        async for kind, value in self._text_events(request):
            if kind == "delta":
                yield TextDelta(value)
            else:
                yield GenerationCompleted("completed")

    async def list_models(self) -> tuple[SIWCModel, ...]:
        """List account-visible models using the selected account's access token."""
        self._ensure_open()
        token = await self._access_token()
        try:
            response = await self._http_client.get(
                f"{_API_ROOT}/models",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
        except httpx.TimeoutException as error:
            raise ProviderError("The SIWC model catalog request timed out.") from error
        except httpx.RequestError as error:
            raise ProviderError("Could not load the SIWC model catalog.") from error
        await self._raise_for_status(response, "model catalog")
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError) as error:
            raise ProviderError("The SIWC model catalog returned invalid JSON.") from error
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            raise ProviderError("The SIWC model catalog response has an invalid shape.")
        result: list[SIWCModel] = []
        for item in models:
            if not isinstance(item, dict) or item.get("visibility") != "list":
                continue
            slug = item.get("slug")
            if isinstance(slug, str) and slug:
                display_name = item.get("display_name")
                result.append(SIWCModel(slug, display_name if isinstance(display_name, str) else slug))
        return tuple(result)

    async def list_efforts(self) -> tuple[str, ...]:
        """Return known Responses effort values; model support can vary."""
        self._ensure_open()
        return _EFFORTS

    async def list_modes(self) -> tuple[str, ...]:
        """Reject mode discovery because Responses does not expose session modes."""
        self._ensure_open()
        raise UnsupportedFeatureError("SIWC Responses does not support mode discovery.")

    async def _generate_once(self, request: GenerationRequest) -> GenerationResponse:
        if request.tools or any(message.role == "tool" or message.tool_calls for message in request.messages):
            return await self._generate_tool_once(request)
        output: list[str] = []
        finish_reason: str | None = None
        async for kind, value in self._text_events(request):
            if kind == "delta":
                output.append(value)
            else:
                finish_reason = "completed"
        text = "".join(output)
        if not text.strip():
            raise ProviderError("The SIWC Responses API returned empty text.")
        return GenerationResponse(text, finish_reason)

    async def _generate_tool_once(self, request: GenerationRequest) -> GenerationResponse:
        token = await self._access_token()
        try:
            response = await self._http_client.post(
                f"{_API_ROOT}/responses",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "text/event-stream",
                    "Content-Type": "application/json",
                },
                json=self._request_body(request, stream=True),
            )
        except httpx.TimeoutException as error:
            raise ProviderError("The SIWC Responses API request timed out.") from error
        except httpx.RequestError as error:
            raise ProviderError("Could not connect to the SIWC Responses API.") from error
        await self._raise_for_status(response, "Responses API")
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type == "application/json":
            try:
                payload = response.json()
            except (json.JSONDecodeError, ValueError) as error:
                raise ProviderError("The SIWC Responses API returned invalid JSON.") from error
            return self._parse_tool_completion(payload, request)

        async for data in _sse_data(response):
            if data == "[DONE]":
                continue
            try:
                event = json.loads(data)
            except json.JSONDecodeError as error:
                raise ProviderError("The SIWC Responses API sent malformed streaming data.") from error
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "response.completed":
                return self._parse_tool_completion(event.get("response"), request)
            if kind in {"response.failed", "response.incomplete", "error"}:
                raise ProviderError(f"The SIWC Responses API ended with {kind}.")
        raise ProviderError("The SIWC Responses API stream ended before response.completed.")

    @staticmethod
    def _parse_tool_completion(payload: object, request: GenerationRequest) -> GenerationResponse:
        if not isinstance(payload, dict) or payload.get("status") != "completed":
            raise ProviderError("The SIWC Responses API did not return a completed response.")
        output = payload.get("output")
        if not isinstance(output, list):
            raise ProviderError("The SIWC Responses API returned an invalid output list.")

        calls: list[tuple[object, object, object]] = []
        text_parts: list[str] = []
        for item in output:
            if not isinstance(item, dict):
                raise ProviderError("The SIWC Responses API returned an invalid output item.")
            if item.get("type") == "function_call":
                calls.append((item.get("call_id"), item.get("name"), item.get("arguments")))
                continue
            if item.get("type") != "message":
                continue
            content = item.get("content")
            if not isinstance(content, list):
                raise ProviderError("The SIWC Responses API returned invalid message content.")
            for part in content:
                if not isinstance(part, dict):
                    raise ProviderError("The SIWC Responses API returned an invalid content item.")
                if part.get("type") == "refusal":
                    raise ProviderRefusalError("The SIWC model refused the request.")
                if part.get("type") == "output_text":
                    text = part.get("text")
                    if not isinstance(text, str):
                        raise ProviderError("The SIWC Responses API returned invalid text output.")
                    text_parts.append(text)

        if len(calls) > 1:
            raise ProviderError("The SIWC Responses API returned multiple tool calls.")
        text = "".join(text_parts)
        if calls:
            if request.tool_choice == "none":
                raise ProviderError("The SIWC Responses API returned a tool call when tool_choice was none.")
            if text:
                raise ProviderError("The SIWC Responses API mixed text and a tool call.")
            call_id, name, arguments = calls[0]
            call = parse_native_tool_call(
                call_id,
                name,
                arguments,
                request.tools,
                provider="SIWC Responses API",
            )
            return GenerationResponse("", "tool_calls", (call,))
        if not text.strip():
            raise ProviderError("The SIWC Responses API returned empty text.")
        return GenerationResponse(text, "completed")

    async def _text_events(self, request: GenerationRequest) -> AsyncIterator[tuple[str, str]]:
        token = await self._access_token()
        try:
            async with self._http_client.stream(
                "POST",
                f"{_API_ROOT}/responses",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "text/event-stream",
                    "Content-Type": "application/json",
                },
                json=self._request_body(request),
            ) as response:
                await self._raise_for_status(response, "Responses API")
                completed = False
                async for data in _sse_data(response):
                    if data == "[DONE]":
                        continue
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError as error:
                        raise ProviderError("The SIWC Responses API sent malformed streaming data.") from error
                    if not isinstance(event, dict):
                        continue
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        delta = event.get("delta")
                        if isinstance(delta, str) and delta:
                            yield "delta", delta
                    elif kind == "response.refusal.delta":
                        raise ProviderRefusalError("The SIWC model refused the request.")
                    elif kind in {"response.failed", "response.incomplete", "error"}:
                        raise ProviderError(f"The SIWC Responses API ended with {kind}.")
                    elif kind == "response.completed":
                        completed = True
                        yield "completed", ""
                if not completed:
                    raise ProviderError("The SIWC Responses API stream ended before response.completed.")
        except (AuthenticationError, ConfigurationError, ProviderError, ProviderRefusalError):
            raise
        except httpx.TimeoutException as error:
            raise ProviderError("The SIWC Responses API request timed out.") from error
        except httpx.RequestError as error:
            raise ProviderError("Could not connect to the SIWC Responses API.") from error

    async def _access_token(self) -> str:
        try:
            token = await asyncio.to_thread(self._authenticator.access_token)
        except AuthenticationError:
            raise
        except Exception as error:
            raise AuthenticationError("Could not obtain the SIWC access token.") from error
        if not isinstance(token, str) or not token:
            raise AuthenticationError("The SIWC authenticator returned an invalid access token.")
        return token

    @staticmethod
    def _request_body(request: GenerationRequest, *, stream: bool = True) -> dict[str, object]:
        instructions: list[str] = []
        input_items: list[dict[str, object]] = []
        for message in request.messages:
            if message.role in {"system", "developer"}:
                assert isinstance(message.content, str)
                instructions.append(message.content)
            else:
                input_items.append(SIWCResponsesClient._message_input(message))
        if not input_items:
            raise ConfigurationError("SIWC requests require at least one user or assistant message.")
        body: dict[str, object] = {
            "model": request.model,
            "input": input_items,
            "store": False,
            "stream": stream,
        }
        if instructions:
            body["instructions"] = "\n\n".join(instructions)
        if request.effort is not None:
            body["reasoning"] = {"effort": request.effort}
        if request.json_schema is not None:
            body["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": request.json_schema.name,
                    "strict": True,
                    "schema": request.json_schema.schema,
                }
            }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "parameters": tool.parameters,
                    "strict": True,
                    **({"description": tool.description} if tool.description is not None else {}),
                }
                for tool in request.tools
            ]
            body["tool_choice"] = request.tool_choice
            body["parallel_tool_calls"] = False
        return body

    @staticmethod
    def _message_input(message: Message) -> dict[str, object]:
        if message.role == "tool":
            return {
                "type": "function_call_output",
                "call_id": message.tool_call_id,
                "output": message.content,
            }
        if message.tool_calls:
            call = message.tool_calls[0]
            return {
                "type": "function_call",
                "call_id": call.id,
                "name": call.name,
                "arguments": json.dumps(
                    call.arguments,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                ),
            }
        return {
            "role": message.role,
            "content": [{"type": "input_text", "text": message.content}],
        }

    @staticmethod
    async def _raise_for_status(response: httpx.Response, operation: str) -> None:
        if response.is_success:
            return
        await SIWCResponsesClient._write_error_debug_log(response, operation)
        if response.status_code in {401, 403}:
            raise AuthenticationError(f"The SIWC {operation} rejected the access token.")
        detail = SIWCResponsesClient._safe_error_metadata(response)
        suffix = f" ({detail})" if detail else ""
        raise ProviderError(
            f"The SIWC {operation} returned HTTP {response.status_code}{suffix}.",
            status_code=response.status_code,
        )

    @staticmethod
    async def _write_error_debug_log(response: httpx.Response, operation: str) -> None:
        path = os.environ.get("UNIFIED_AI_CLIENT_SIWC_ERROR_LOG")
        if not path:
            return
        try:
            body = await response.aread()
        except httpx.HTTPError:
            body = b""
        record = {
            "operation": operation,
            "status_code": response.status_code,
            "content_type": response.headers.get("content-type"),
            "request_id": response.headers.get("x-request-id"),
            "response_body": body.decode("utf-8", errors="replace"),
        }
        try:
            await asyncio.to_thread(SIWCResponsesClient._append_debug_record, path, record)
        except OSError:
            # Diagnostics must not replace the provider error being reported.
            return

    @staticmethod
    def _append_debug_record(path: str, record: dict[str, object]) -> None:
        with open(path, "a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(record, ensure_ascii=False) + "\n")

    @staticmethod
    def _safe_error_metadata(response: httpx.Response) -> str:
        content_type = response.headers.get("content-type", "unknown").split(";", 1)[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9.+/_-]{1,80}", content_type):
            content_type = "other"
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError):
            return f"error_metadata=unavailable, content_type={content_type}, response_format=non_json"
        if not isinstance(payload, dict):
            payload_type = "array" if isinstance(payload, list) else type(payload).__name__
            return (
                f"error_metadata=unavailable, content_type={content_type}, "
                f"response_format=json, payload_type={payload_type}"
            )
        error = payload.get("error")
        if not isinstance(error, dict):
            top_level_fields = sorted(
                field
                for field in payload
                if field in {"error", "detail", "message", "code", "type", "param", "status", "id"}
            )
            fields = ",".join(top_level_fields) or "none"
            error_type = type(error).__name__ if "error" in payload else "missing"
            return (
                f"error_metadata=unavailable, content_type={content_type}, "
                f"response_format=json, top_level_fields={fields}, error_field_type={error_type}"
            )
        details: list[str] = []
        for field, label in (("type", "type"), ("code", "code"), ("param", "parameter")):
            value = error.get(field)
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.\[\]-]{1,80}", value):
                details.append(f"{label}={value}")
        if details:
            return ", ".join(details)
        fields = sorted(field for field in error if field in {"type", "code", "param", "message"})
        field_list = ",".join(fields) or "none"
        return (
            f"error_metadata=unavailable, content_type={content_type}, "
            f"response_format=json, error_fields={field_list}"
        )

    def _ensure_open(self) -> None:
        if self._closed:
            raise ConfigurationError("The SIWC client is closed.")

    @staticmethod
    def _ensure_request_supported(request: GenerationRequest) -> None:
        if request.temperature is not None or request.max_tokens is not None or request.stop is not None:
            raise UnsupportedFeatureError(
                "The SIWC Responses adapter does not support these generation controls."
            )


async def _sse_data(response: httpx.Response) -> AsyncIterator[str]:
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if not line:
            if data_lines:
                yield "\n".join(data_lines)
                data_lines.clear()
            continue
        if line.startswith(":"):
            continue
        field, separator, value = line.partition(":")
        if separator and field == "data":
            data_lines.append(value[1:] if value.startswith(" ") else value)
    if data_lines:
        yield "\n".join(data_lines)
