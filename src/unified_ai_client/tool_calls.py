"""Parse and validate application tool calls from native and prompt-mediated providers."""

import json
import re
import uuid
from typing import Any

from unified_ai_client.errors import ProviderError, StructuredOutputValidationError
from unified_ai_client.models import ToolCall, ToolDefinition
from unified_ai_client.structured_output import validate_structured_output

_OPEN = "<tool_call>"
_CLOSE = "</tool_call>"


def parse_application_tool_call(
    text: str,
    tools: tuple[ToolDefinition, ...],
) -> ToolCall | None:
    """Return one schema-valid tool call, or None for an ordinary text response."""
    try:
        if len(text.encode("utf-8")) > 256 * 1024:
            raise ValueError
        content = text.strip()
        if not any(marker in content for marker in (_OPEN, _CLOSE, "<tool_call")):
            return None
        if not content.startswith(_OPEN) or not content.endswith(_CLOSE):
            raise ValueError
        value = json.loads(
            content[len(_OPEN) : -len(_CLOSE)],
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if not isinstance(value, dict) or set(value) != {"name", "arguments"}:
            raise ValueError
        name = value["name"]
        arguments = value["arguments"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            raise ValueError
        if not isinstance(arguments, dict):
            raise ValueError
        tool = next((candidate for candidate in tools if candidate.name == name), None)
        if tool is None:
            raise ValueError
        encoded_arguments = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
        validate_structured_output(encoded_arguments, tool.parameters)
        return ToolCall(uuid.uuid4().hex, name, arguments)
    except StructuredOutputValidationError as error:
        raise ProviderError("The ACP agent returned invalid tool arguments.") from error
    except (UnicodeError, ValueError, TypeError, RecursionError, OverflowError):
        raise ProviderError("The ACP agent returned an invalid tool call.") from None


def parse_native_tool_call(
    call_id: object,
    name: object,
    arguments_text: object,
    tools: tuple[ToolDefinition, ...],
    *,
    provider: str,
) -> ToolCall:
    """Parse one native function call and validate it against the offered tools."""
    if not isinstance(call_id, str) or not isinstance(name, str):
        raise ProviderError(f"The {provider} response contained an invalid tool call.")
    if not isinstance(arguments_text, str):
        raise ProviderError(f"The {provider} response contained invalid tool arguments.")
    try:
        if len(arguments_text.encode("utf-8")) > 256 * 1024:
            raise ProviderError(f"The {provider} response contained oversized tool arguments.")
    except UnicodeError:
        raise ProviderError(f"The {provider} response contained invalid tool arguments.") from None
    definition = next((tool for tool in tools if tool.name == name), None)
    if definition is None:
        raise ProviderError(f"The {provider} response contained an unknown tool name.")
    try:
        validate_structured_output(arguments_text, definition.parameters)
        arguments = json.loads(arguments_text)
        return ToolCall(call_id, name, arguments)
    except StructuredOutputValidationError:
        raise ProviderError(
            f"The {provider} response returned tool arguments that failed schema validation."
        ) from None
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ProviderError(f"The {provider} response returned invalid tool arguments.") from None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key.")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")
