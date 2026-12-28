"""Backend-neutral text generation requests, results, and stream events."""

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from unified_ai_client.errors import ConfigurationError
from unified_ai_client.structured_output import check_json_schema

MessageRole = Literal["system", "developer", "user", "assistant", "tool"]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One validated application tool call returned by a provider."""

    id: str
    name: str
    arguments: dict[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not 1 <= len(self.id) <= 128:
            raise ConfigurationError("Tool call id must contain 1 to 128 characters.")
        if not isinstance(self.name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.name):
            raise ConfigurationError("Tool call name is invalid.")
        if not isinstance(self.arguments, dict):
            raise ConfigurationError("Tool call arguments must be an object.")
        object.__setattr__(self, "arguments", _copy_json_object(self.arguments, "Tool call arguments"))


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """A JSON Schema-backed application tool offered to a provider."""

    name: str
    parameters: dict[str, Any]
    description: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.name):
            raise ConfigurationError("Tool name is invalid.")
        if self.description is not None and not isinstance(self.description, str):
            raise ConfigurationError("Tool description must be text.")
        if not isinstance(self.parameters, dict) or self.parameters.get("type") != "object":
            raise ConfigurationError("Tool parameters must use an object JSON Schema.")
        normalized = _copy_json_object(self.parameters, "Tool parameters")
        check_json_schema(normalized)
        object.__setattr__(self, "parameters", normalized)


@dataclass(frozen=True, slots=True)
class Message:
    """One text message in a generation request."""

    role: MessageRole
    content: str | None
    tool_call_id: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.role, str) or self.role not in {
            "system",
            "developer",
            "user",
            "assistant",
            "tool",
        }:
            raise ConfigurationError("Message role is unsupported.")
        if not isinstance(self.tool_calls, (list, tuple)):
            raise ConfigurationError("Message tool_calls must be a list or tuple.")
        calls = tuple(self.tool_calls)
        if not all(isinstance(call, ToolCall) for call in calls):
            raise ConfigurationError("Message tool_calls must contain ToolCall values.")
        if self.role == "assistant" and calls:
            if self.content is not None or len(calls) != 1 or self.tool_call_id is not None:
                raise ConfigurationError("Assistant tool call messages must contain one call and no text.")
        elif self.role == "tool":
            if (
                not isinstance(self.content, str)
                or not isinstance(self.tool_call_id, str)
                or not 1 <= len(self.tool_call_id) <= 128
                or calls
            ):
                raise ConfigurationError("Tool result messages require text and a tool call id.")
        elif not isinstance(self.content, str) or self.tool_call_id is not None or calls:
            raise ConfigurationError("Text messages must contain text and no tool call fields.")
        object.__setattr__(self, "tool_calls", calls)


@dataclass(frozen=True, slots=True)
class JsonSchemaFormat:
    """Request JSON output that conforms to the supplied JSON Schema."""

    name: str
    schema: dict[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ConfigurationError("JSON Schema format name must not be empty.")
        if not isinstance(self.schema, dict):
            raise ConfigurationError("JSON Schema must be an object.")
        try:
            normalized = json.loads(
                json.dumps(self.schema, ensure_ascii=False, allow_nan=False)
            )
        except (TypeError, ValueError) as error:
            raise ConfigurationError("JSON Schema must contain only JSON values.") from error
        check_json_schema(normalized)
        object.__setattr__(self, "schema", normalized)


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    """A single text generation request."""

    model: str
    messages: tuple[Message, ...]
    json_schema: JsonSchemaFormat | None = None
    tools: tuple[ToolDefinition, ...] = ()
    tool_choice: Literal["auto", "none"] = "auto"
    effort: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    stop: str | tuple[str, ...] | list[str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ConfigurationError("Model must not be empty.")
        if not isinstance(self.messages, (list, tuple)):
            raise ConfigurationError("Messages must be a list or tuple.")
        messages = tuple(self.messages)
        if not messages:
            raise ConfigurationError("At least one message is required.")
        if not all(isinstance(message, Message) for message in messages):
            raise ConfigurationError("Messages must contain Message values.")
        if not isinstance(self.tools, (list, tuple)):
            raise ConfigurationError("tools must be a list or tuple.")
        tools = tuple(self.tools)
        if len(tools) > 32 or not all(isinstance(tool, ToolDefinition) for tool in tools):
            raise ConfigurationError("tools must contain at most 32 ToolDefinition values.")
        names = [tool.name for tool in tools]
        if len(set(names)) != len(names):
            raise ConfigurationError("Tool names must be unique.")
        tool_payload = [
            {"name": tool.name, "description": tool.description, "parameters": tool.parameters}
            for tool in tools
        ]
        try:
            tool_payload_size = len(
                json.dumps(tool_payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            )
        except (TypeError, ValueError, RecursionError, UnicodeError) as error:
            raise ConfigurationError("Tool definitions must contain only JSON values.") from error
        if tool_payload_size > 128 * 1024:
            raise ConfigurationError("Tool definitions exceed the 128 KiB limit.")
        if not isinstance(self.tool_choice, str) or self.tool_choice not in {"auto", "none"}:
            raise ConfigurationError("tool_choice must be 'auto' or 'none'.")
        if self.effort is not None and (
            not isinstance(self.effort, str) or not self.effort.strip()
        ):
            raise ConfigurationError("effort must be a non-empty string or None.")
        _validate_request_controls(self.temperature, self.max_tokens, self.stop)
        if self.json_schema is not None and tools:
            raise ConfigurationError("JSON Schema output and application tools cannot be requested together.")

        tools_by_name = set(names)
        pending_call_id: str | None = None
        for message in messages:
            if pending_call_id is not None:
                if message.role != "tool" or message.tool_call_id != pending_call_id:
                    raise ConfigurationError("A tool call must be followed by its matching tool result.")
                pending_call_id = None
                continue
            if message.role == "tool":
                raise ConfigurationError("A tool result must match a pending assistant tool call.")
            if message.tool_calls:
                call = message.tool_calls[0]
                if call.name not in tools_by_name:
                    raise ConfigurationError("Assistant tool call name must match a provided tool definition.")
                pending_call_id = call.id
        if pending_call_id is not None:
            raise ConfigurationError("A tool call must include its matching tool result.")
        object.__setattr__(self, "messages", messages)
        object.__setattr__(self, "tools", tools)
        if isinstance(self.stop, list):
            object.__setattr__(self, "stop", tuple(self.stop))


@dataclass(frozen=True, slots=True)
class TextCompletionRequest:
    """A raw-prompt text completion request for compatible legacy endpoints."""

    model: str
    prompt: str
    temperature: float | None = None
    max_tokens: int | None = None
    stop: str | tuple[str, ...] | list[str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ConfigurationError("Model must not be empty.")
        if not isinstance(self.prompt, str) or not self.prompt:
            raise ConfigurationError("Text completion prompt must not be empty.")
        _validate_request_controls(self.temperature, self.max_tokens, self.stop)
        if isinstance(self.stop, list):
            object.__setattr__(self, "stop", tuple(self.stop))


@dataclass(frozen=True, slots=True)
class GenerationResponse:
    """A completed text generation result."""

    text: str
    finish_reason: str | None
    tool_calls: tuple[ToolCall, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ConfigurationError("Generation response text must be text.")
        if self.finish_reason is not None and not isinstance(self.finish_reason, str):
            raise ConfigurationError("Generation finish reason must be text or None.")
        if not isinstance(self.tool_calls, (list, tuple)):
            raise ConfigurationError("Generation response tool_calls must be a list or tuple.")
        calls = tuple(self.tool_calls)
        if len(calls) > 1 or not all(isinstance(call, ToolCall) for call in calls):
            raise ConfigurationError("Generation response supports at most one ToolCall.")
        if calls and self.text:
            raise ConfigurationError("Generation response cannot contain both text and a tool call.")
        object.__setattr__(self, "tool_calls", calls)


@dataclass(frozen=True, slots=True)
class TextDelta:
    """A text fragment emitted by a streaming generation request."""

    text: str


@dataclass(frozen=True, slots=True)
class GenerationCompleted:
    """Terminal metadata emitted after a stream completes successfully."""

    finish_reason: str


def _copy_json_object(value: dict[str, Any], label: str) -> dict[str, Any]:
    try:
        normalized = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as error:
        raise ConfigurationError(f"{label} must contain only JSON values.") from error
    if not isinstance(normalized, dict):
        raise ConfigurationError(f"{label} must be an object.")
    return normalized


def _validate_request_controls(
    temperature: float | None,
    max_tokens: int | None,
    stop: str | tuple[str, ...] | list[str] | None,
) -> None:
    if temperature is not None and (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or (isinstance(temperature, float) and not math.isfinite(temperature))
        or temperature < 0
    ):
        raise ConfigurationError("temperature must be a finite non-negative number or None.")
    if max_tokens is not None and (
        isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0
    ):
        raise ConfigurationError("max_tokens must be a positive integer or None.")
    if stop is None:
        return
    if isinstance(stop, str):
        if not stop:
            raise ConfigurationError("stop must contain non-empty strings.")
        return
    if not isinstance(stop, (list, tuple)) or not 1 <= len(stop) <= 4:
        raise ConfigurationError("stop must be text or a sequence of one to four strings.")
    if not all(isinstance(item, str) and item for item in stop):
        raise ConfigurationError("stop must contain non-empty strings.")
