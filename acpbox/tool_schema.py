"""Validate client tool schemas and arguments."""

import json
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from referencing import Registry

_KEYWORDS = frozenset({
    "$schema", "type", "properties", "required", "additionalProperties", "items", "enum", "anyOf",
    "minLength", "minItems", "maxItems", "minimum", "maximum", "exclusiveMinimum", "title", "description", "default",
})
_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def validate_tool_schema(schema: dict[str, Any]) -> None:
    """Reject unsupported or malformed tool schemas."""
    try:
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError("Invalid tool schema")
        if len(json.dumps(schema, ensure_ascii=True, allow_nan=False).encode()) > 128 * 1024:
            raise ValueError("Tool schema is too large")
        _check_schema_tree(schema, 0, [0], 1)
        Draft202012Validator.check_schema(schema)
    except (SchemaError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid tool schema") from exc


def _check_schema_tree(schema: Any, depth: int, budget: list[int], branches: int) -> None:
    if not isinstance(schema, dict) or depth > 16:
        raise ValueError("Unsupported tool schema")
    budget[0] += 1
    if budget[0] > 1024 or set(schema) - _KEYWORDS:
        raise ValueError("Unsupported tool schema")
    if "$schema" in schema and (depth != 0 or schema["$schema"] != _DIALECT):
        raise ValueError("Unsupported tool schema dialect")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("Invalid tool schema")
    for value in properties.values():
        _check_schema_tree(value, depth + 1, budget, branches)
    if "items" in schema:
        _check_schema_tree(schema["items"], depth + 1, budget, branches)
    if "additionalProperties" in schema and not isinstance(schema["additionalProperties"], bool):
        raise ValueError("Unsupported tool schema")
    if "anyOf" in schema:
        alternatives = schema["anyOf"]
        if not isinstance(alternatives, list) or not 1 <= len(alternatives) <= 8:
            raise ValueError("Unsupported tool schema")
        branches *= len(alternatives)
        if branches > 64:
            raise ValueError("Unsupported tool schema")
        for value in alternatives:
            _check_schema_tree(value, depth + 1, budget, branches)


def validate_tool_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> None:
    """Reject unsupported schemas and arguments that do not satisfy them."""
    validate_tool_schema(schema)
    try:
        if not isinstance(arguments, dict):
            raise ValueError("Invalid tool schema or arguments")
        if len(json.dumps(arguments, ensure_ascii=True, allow_nan=False).encode()) > 64 * 1024:
            raise ValueError("Tool arguments are too large")
        Draft202012Validator(schema, registry=Registry()).validate(arguments)
    except (ValidationError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid tool schema or arguments") from exc
