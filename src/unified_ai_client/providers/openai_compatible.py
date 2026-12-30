"""Asynchronous text generation through OpenAI-compatible completion APIs."""

import json
import math
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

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
    TextCompletionRequest,
    TextDelta,
    ToolCall,
)
from unified_ai_client.structured_retry import (
    generate_with_json_schema_repair,
    validate_repair_limit,
)
from unified_ai_client.tool_calls import parse_native_tool_call


@dataclass(frozen=True, slots=True)
class OpenAICompatibleModel:
    """A model listed by an OpenAI-compatible endpoint."""

    model_id: str
    owned_by: str | None = None


@dataclass(frozen=True, slots=True)
class EffortCandidates:
    """Possible effort values and the source that provided them."""

    values: tuple[str, ...]
    source: Literal["lm_studio", "fallback"]


_FALLBACK_EFFORT_CANDIDATES = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_EFFORT_CANDIDATE_TIMEOUT_SECONDS = 5.0


class OpenAICompatibleClient:
    """Generate text using a caller-configured OpenAI-compatible endpoint."""

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        effort_field: Literal["reasoning_effort", "effort"] | None = None,
        timeout_seconds: float = 120.0,
        http_client: httpx.AsyncClient | None = None,
        json_schema_max_retries: int = 2,
    ) -> None:
        normalized_url = base_url.rstrip("/")
        parsed_url = urlsplit(normalized_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
            raise ConfigurationError("base_url must be an absolute HTTP or HTTPS URL.")
        if parsed_url.username or parsed_url.password or parsed_url.query or parsed_url.fragment:
            raise ConfigurationError("base_url must not contain credentials, a query, or a fragment.")
        if effort_field is not None and effort_field not in {"reasoning_effort", "effort"}:
            raise ConfigurationError("effort_field must be 'reasoning_effort', 'effort', or None.")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ConfigurationError("timeout_seconds must be a finite positive number.")
        validate_repair_limit(json_schema_max_retries, setting_name="json_schema_max_retries")

        self._base_url = normalized_url
        self._api_key = api_key
        self._effort_field = effort_field
        self._json_schema_max_retries = json_schema_max_retries
        self._http_client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            trust_env=True,
        )
        self._owns_http_client = http_client is None
        self._closed = False

    def __repr__(self) -> str:
        return f"OpenAICompatibleClient(base_url={self._base_url!r})"

    async def __aenter__(self) -> "OpenAICompatibleClient":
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

    async def list_models(self) -> tuple[OpenAICompatibleModel, ...]:
        """List models exposed by the configured endpoint's `/models` route."""
        self._ensure_open()
        try:
            response = await self._http_client.get(
                f"{self._base_url}/models",
                headers=self._headers(),
            )
        except httpx.TimeoutException as error:
            raise ProviderError("The OpenAI-compatible model catalog request timed out.") from error
        except httpx.RequestError as error:
            raise ProviderError("Could not load the OpenAI-compatible model catalog.") from error
        self._raise_for_status(response)
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError) as error:
            raise ProviderError("The OpenAI-compatible model catalog returned invalid JSON.") from error
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            raise ProviderError("The OpenAI-compatible model catalog response has an invalid shape.")
        models: list[OpenAICompatibleModel] = []
        for item in data:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                continue
            owned_by = item.get("owned_by")
            models.append(
                OpenAICompatibleModel(
                    item["id"],
                    owned_by if isinstance(owned_by, str) else None,
                )
            )
        return tuple(models)

    async def list_efforts(self) -> tuple[str, ...]:
        """Reject effort discovery because compatible endpoints vary by provider."""
        self._ensure_open()
        raise UnsupportedFeatureError(
            "The OpenAI-compatible adapter does not define a common effort catalog."
        )

    async def list_effort_candidates(self, model_id: str) -> EffortCandidates:
        """Return LM Studio model options or common fallback candidates.

        The LM Studio endpoint is provider-specific and is not part of the OpenAI-compatible
        API. Any unavailable or unrecognized response falls back to values that may be accepted
        by some compatible endpoints; the fallback does not claim model support.
        """
        self._ensure_open()
        model_id = model_id.strip()
        if not model_id:
            raise ConfigurationError("model_id must not be empty.")

        root_url = self._base_url[:-3] if self._base_url.endswith("/v1") else self._base_url
        try:
            response = await self._http_client.get(
                f"{root_url}/api/v1/models",
                headers=self._headers(),
                timeout=_EFFORT_CANDIDATE_TIMEOUT_SECONDS,
            )
        except httpx.RequestError:
            return EffortCandidates(_FALLBACK_EFFORT_CANDIDATES, "fallback")

        if response.status_code >= 400:
            return EffortCandidates(_FALLBACK_EFFORT_CANDIDATES, "fallback")
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError):
            return EffortCandidates(_FALLBACK_EFFORT_CANDIDATES, "fallback")
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            return EffortCandidates(_FALLBACK_EFFORT_CANDIDATES, "fallback")

        for model in models:
            if not isinstance(model, dict) or model.get("key") != model_id:
                continue
            capabilities = model.get("capabilities")
            reasoning = capabilities.get("reasoning") if isinstance(capabilities, dict) else None
            allowed_options = reasoning.get("allowed_options") if isinstance(reasoning, dict) else None
            if isinstance(allowed_options, list) and allowed_options and all(
                isinstance(option, str) and option for option in allowed_options
            ):
                return EffortCandidates(tuple(allowed_options), "lm_studio")
            break

        return EffortCandidates(_FALLBACK_EFFORT_CANDIDATES, "fallback")

    async def list_modes(self) -> tuple[str, ...]:
        """Reject mode discovery because compatible endpoints have no common modes API."""
        self._ensure_open()
        raise UnsupportedFeatureError("The OpenAI-compatible adapter does not support mode discovery.")

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        """Return a schema-validated response, repairing invalid structured output."""
        self._ensure_open()
        self._ensure_request_supported(request)
        return await generate_with_json_schema_repair(
            request,
            self._generate_once,
            max_retries=self._json_schema_max_retries,
        )

    async def complete_text(self, request: TextCompletionRequest) -> GenerationResponse:
        """Generate from one raw prompt through the `/completions` endpoint."""
        self._ensure_open()
        try:
            response = await self._http_client.post(
                f"{self._base_url}/completions",
                headers=self._headers(),
                json=self._text_completion_body(request, stream=False),
            )
        except httpx.TimeoutException as error:
            raise ProviderError("The OpenAI-compatible text completion request timed out.") from error
        except httpx.RequestError as error:
            raise ProviderError("Could not connect to the OpenAI-compatible endpoint.") from error
        self._raise_for_status(response)
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError) as error:
            raise ProviderError("The OpenAI-compatible endpoint returned invalid JSON.") from error
        if not isinstance(payload, dict):
            raise ProviderError("The OpenAI-compatible endpoint returned an invalid response.")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderError("The OpenAI-compatible response did not contain a completion choice.")
        text = choices[0].get("text")
        finish_reason = choices[0].get("finish_reason")
        if not isinstance(text, str) or (finish_reason is not None and not isinstance(finish_reason, str)):
            raise ProviderError("The OpenAI-compatible response contained an invalid text completion.")
        return GenerationResponse(text=text, finish_reason=finish_reason)

    async def stream_text(
        self, request: TextCompletionRequest
    ) -> AsyncGenerator[TextDelta | GenerationCompleted, None]:
        """Stream raw-prompt text completions from the `/completions` endpoint."""
        self._ensure_open()
        try:
            async with self._http_client.stream(
                "POST",
                f"{self._base_url}/completions",
                headers=self._headers(),
                json=self._text_completion_body(request, stream=True),
            ) as response:
                self._raise_for_status(response)
                finish_reason: str | None = None
                received_done = False
                async for data in self._sse_data(response):
                    if data == "[DONE]":
                        received_done = True
                        break
                    event = self._parse_event(data)
                    choices = event.get("choices")
                    if not isinstance(choices, list):
                        if "error" in event:
                            raise ProviderError("The OpenAI-compatible endpoint reported an error.")
                        continue
                    if not choices:
                        continue
                    choice = choices[0]
                    if not isinstance(choice, dict):
                        raise ProviderError("The OpenAI-compatible stream contained an invalid choice.")
                    text = choice.get("text", "")
                    if not isinstance(text, str):
                        raise ProviderError("The OpenAI-compatible stream contained invalid text.")
                    if text:
                        yield TextDelta(text)
                    reason = choice.get("finish_reason")
                    if reason is not None and not isinstance(reason, str):
                        raise ProviderError("The OpenAI-compatible stream had an invalid finish reason.")
                    if reason is not None:
                        finish_reason = reason
                if not received_done or finish_reason is None:
                    raise ProviderError("The OpenAI-compatible text stream ended before completion.")
                yield GenerationCompleted(finish_reason)
        except (
            AuthenticationError,
            ConfigurationError,
            ProviderError,
            ProviderRefusalError,
            UnsupportedFeatureError,
        ):
            raise
        except httpx.TimeoutException as error:
            raise ProviderError("The OpenAI-compatible text stream timed out.") from error
        except httpx.RequestError as error:
            raise ProviderError("Could not read the OpenAI-compatible text stream.") from error

    async def _generate_once(self, request: GenerationRequest) -> GenerationResponse:
        """Perform one non-streaming provider request."""
        self._ensure_open()
        try:
            response = await self._http_client.post(
                f"{self._base_url}/chat/completions",
                headers=self._headers(),
                json=self._request_body(request, stream=False),
            )
        except httpx.TimeoutException as error:
            raise ProviderError("The OpenAI-compatible request timed out.") from error
        except httpx.RequestError as error:
            raise ProviderError("Could not connect to the OpenAI-compatible endpoint.") from error

        self._raise_for_status(response)
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError) as error:
            raise ProviderError("The OpenAI-compatible endpoint returned invalid JSON.") from error
        return self._parse_completion(payload, request)

    async def stream(
        self, request: GenerationRequest
    ) -> AsyncGenerator[TextDelta | GenerationCompleted, None]:
        """Yield text fragments followed by one successful completion event."""
        self._ensure_open()
        self._ensure_request_supported(request)
        if request.tools or any(message.role == "tool" or message.tool_calls for message in request.messages):
            raise UnsupportedFeatureError(
                "OpenAI-compatible application tool calls are not supported in streaming mode."
            )
        if request.json_schema is not None:
            raise UnsupportedFeatureError(
                "JSON Schema-constrained requests are not supported in streaming mode."
            )
        try:
            async with self._http_client.stream(
                "POST",
                f"{self._base_url}/chat/completions",
                headers=self._headers(),
                json=self._request_body(request, stream=True),
            ) as response:
                self._raise_for_status(response)
                finish_reason: str | None = None
                received_done = False
                async for data in self._sse_data(response):
                    if data == "[DONE]":
                        received_done = True
                        break
                    event = self._parse_event(data)
                    choices = event.get("choices")
                    if not isinstance(choices, list):
                        if "error" in event:
                            raise ProviderError("The OpenAI-compatible endpoint reported an error.")
                        continue
                    if not choices:
                        continue
                    choice = choices[0]
                    if not isinstance(choice, dict):
                        raise ProviderError("The OpenAI-compatible stream contained an invalid choice.")
                    delta = choice.get("delta", {})
                    if not isinstance(delta, dict):
                        raise ProviderError("The OpenAI-compatible stream contained an invalid delta.")
                    if delta.get("tool_calls") or delta.get("function_call"):
                        raise ProviderError(
                            "The OpenAI-compatible endpoint returned an unexpected tool call in a text stream."
                        )
                    if delta.get("refusal"):
                        raise ProviderRefusalError("The OpenAI-compatible endpoint refused the request.")
                    content = delta.get("content")
                    if content is not None:
                        if not isinstance(content, str):
                            raise UnsupportedFeatureError(
                                "Only text content is supported by this client."
                            )
                        if content:
                            yield TextDelta(content)
                    reason = choice.get("finish_reason")
                    if reason is not None:
                        if not isinstance(reason, str):
                            raise ProviderError("The OpenAI-compatible stream had an invalid finish reason.")
                        if reason in {"tool_calls", "function_call"}:
                            raise ProviderError(
                                "The OpenAI-compatible endpoint ended a text stream with an unexpected tool call."
                            )
                        finish_reason = reason
                if not received_done:
                    raise ProviderError("The OpenAI-compatible stream ended before [DONE].")
                if finish_reason is None:
                    raise ProviderError("The OpenAI-compatible stream ended without a finish reason.")
                yield GenerationCompleted(finish_reason)
        except (
            AuthenticationError,
            ConfigurationError,
            ProviderError,
            ProviderRefusalError,
            UnsupportedFeatureError,
        ):
            raise
        except httpx.TimeoutException as error:
            raise ProviderError("The OpenAI-compatible stream timed out.") from error
        except httpx.RequestError as error:
            raise ProviderError("Could not read the OpenAI-compatible stream.") from error

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _request_body(self, request: GenerationRequest, *, stream: bool) -> dict[str, object]:
        body: dict[str, object] = {
            "model": request.model,
            "messages": [self._message_body(message) for message in request.messages],
            "stream": stream,
        }
        if request.effort is not None:
            assert self._effort_field is not None
            body[self._effort_field] = request.effort
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.max_tokens is not None:
            body["max_tokens"] = request.max_tokens
        if request.stop is not None:
            body["stop"] = request.stop
        if request.json_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.json_schema.name,
                    "strict": True,
                    "schema": request.json_schema.schema,
                },
            }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "parameters": tool.parameters,
                        **({"description": tool.description} if tool.description is not None else {}),
                    },
                }
                for tool in request.tools
            ]
            body["tool_choice"] = request.tool_choice
            body["parallel_tool_calls"] = False
        return body

    @staticmethod
    def _text_completion_body(
        request: TextCompletionRequest, *, stream: bool
    ) -> dict[str, object]:
        body: dict[str, object] = {
            "model": request.model,
            "prompt": request.prompt,
            "stream": stream,
        }
        if request.temperature is not None:
            body["temperature"] = request.temperature
        if request.max_tokens is not None:
            body["max_tokens"] = request.max_tokens
        if request.stop is not None:
            body["stop"] = request.stop
        return body

    @staticmethod
    def _message_body(message: Message) -> dict[str, object]:
        if message.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id,
                "content": message.content,
            }
        if message.tool_calls:
            call = message.tool_calls[0]
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(
                                call.arguments,
                                ensure_ascii=False,
                                separators=(",", ":"),
                                allow_nan=False,
                            ),
                        },
                    }
                ],
            }
        return {"role": message.role, "content": message.content}

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        if response.is_success:
            return
        if response.status_code in {401, 403}:
            raise AuthenticationError(
                f"The OpenAI-compatible endpoint rejected authentication with HTTP {response.status_code}."
            )
        if response.status_code == 400:
            raise ProviderError(
                "The OpenAI-compatible endpoint rejected the request with HTTP 400. "
                "Check that the configured model ID matches the endpoint's model catalog "
                "(`list models`) and review the request options.",
                status_code=response.status_code,
            )
        raise ProviderError(
            f"The OpenAI-compatible endpoint returned HTTP {response.status_code}.",
            status_code=response.status_code,
        )

    @staticmethod
    def _parse_completion(payload: object, request: GenerationRequest) -> GenerationResponse:
        if not isinstance(payload, dict):
            raise ProviderError("The OpenAI-compatible endpoint returned an invalid response.")
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderError("The OpenAI-compatible response did not contain a completion choice.")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise ProviderError("The OpenAI-compatible response did not contain a message.")
        if message.get("function_call") is not None:
            raise ProviderError("The OpenAI-compatible endpoint returned a legacy function call.")
        if message.get("refusal"):
            raise ProviderRefusalError("The OpenAI-compatible endpoint refused the request.")
        reason = choice.get("finish_reason")
        if reason is not None and not isinstance(reason, str):
            raise ProviderError("The OpenAI-compatible response had an invalid finish reason.")
        raw_tool_calls = message.get("tool_calls")
        if raw_tool_calls is not None:
            if not isinstance(raw_tool_calls, list):
                raise ProviderError("The OpenAI-compatible response contained invalid tool calls.")
            if len(raw_tool_calls) > 1:
                raise ProviderError("The OpenAI-compatible endpoint returned multiple tool calls.")
            if raw_tool_calls:
                if not request.tools:
                    raise ProviderError("The OpenAI-compatible endpoint returned an unrequested tool call.")
                if request.tool_choice == "none":
                    raise ProviderError("The OpenAI-compatible endpoint returned a tool call when tool_choice was none.")
                if reason not in {None, "tool_calls"}:
                    raise ProviderError("The OpenAI-compatible response had an inconsistent tool-call finish reason.")
                content = message.get("content")
                if content not in (None, ""):
                    raise ProviderError("The OpenAI-compatible response mixed text and a tool call.")
                tool_call = OpenAICompatibleClient._parse_tool_call(raw_tool_calls[0], request)
                return GenerationResponse(text="", finish_reason=reason, tool_calls=(tool_call,))
        if reason in {"tool_calls", "function_call"}:
            raise ProviderError("The OpenAI-compatible response ended with no usable tool call.")
        content = message.get("content")
        if not isinstance(content, str):
            raise UnsupportedFeatureError("Only text content is supported by this client.")
        return GenerationResponse(text=content, finish_reason=reason)

    @staticmethod
    def _parse_tool_call(payload: object, request: GenerationRequest) -> ToolCall:
        if not isinstance(payload, dict) or payload.get("type") != "function":
            raise ProviderError("The OpenAI-compatible response contained an invalid tool call.")
        call_id = payload.get("id")
        function = payload.get("function")
        if not isinstance(call_id, str) or not isinstance(function, dict):
            raise ProviderError("The OpenAI-compatible response contained an invalid tool call.")
        return parse_native_tool_call(
            call_id,
            function.get("name"),
            function.get("arguments"),
            request.tools,
            provider="OpenAI-compatible endpoint",
        )

    @staticmethod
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

    @staticmethod
    def _parse_event(data: str) -> dict[str, object]:
        try:
            payload = json.loads(data)
        except json.JSONDecodeError as error:
            raise ProviderError("The OpenAI-compatible stream contained invalid JSON.") from error
        if not isinstance(payload, dict):
            raise ProviderError("The OpenAI-compatible stream contained an invalid event.")
        return payload

    def _ensure_open(self) -> None:
        if self._closed:
            raise ConfigurationError("The OpenAI-compatible client is closed.")

    def _ensure_request_supported(self, request: GenerationRequest) -> None:
        if request.effort is not None and self._effort_field is None:
            raise UnsupportedFeatureError(
                "OpenAI-compatible effort requires an explicit effort_field setting."
            )
