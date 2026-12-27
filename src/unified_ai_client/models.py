"""Backend-neutral text generation requests, results, and stream events."""

import json
from dataclasses import dataclass
from typing import Any, Literal

from unified_ai_client.errors import ConfigurationError
from unified_ai_client.structured_output import check_json_schema

MessageRole = Literal["system", "developer", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class Message:
    """One text message in a generation request."""

    role: MessageRole
    content: str

    def __post_init__(self) -> None:
        if not isinstance(self.role, str) or self.role not in {
            "system",
            "developer",
            "user",
            "assistant",
        }:
            raise ConfigurationError("Message role is unsupported.")
        if not isinstance(self.content, str):
            raise ConfigurationError("Message content must be text.")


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
        object.__setattr__(self, "messages", messages)


@dataclass(frozen=True, slots=True)
class GenerationResponse:
    """A completed text generation result."""

    text: str
    finish_reason: str | None


@dataclass(frozen=True, slots=True)
class TextDelta:
    """A text fragment emitted by a streaming generation request."""

    text: str


@dataclass(frozen=True, slots=True)
class GenerationCompleted:
    """Terminal metadata emitted after a stream completes successfully."""

    finish_reason: str
