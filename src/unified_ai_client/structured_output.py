"""JSON parsing and validation shared by structured-output adapters."""

import json
from collections.abc import Iterable
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError

from unified_ai_client.errors import ConfigurationError, StructuredOutputValidationError

_MAX_REPORTED_ERRORS = 10


def check_json_schema(schema: dict[str, Any]) -> None:
    """Reject schemas that are invalid under JSON Schema Draft 2020-12."""
    schema_dialect = schema.get("$schema")
    expected_dialect = Draft202012Validator.META_SCHEMA["$id"]
    if schema_dialect is not None and schema_dialect != expected_dialect:
        raise ConfigurationError("JSON Schema must use Draft 2020-12.")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise ConfigurationError("JSON Schema is invalid under Draft 2020-12.") from None


def validate_structured_output(text: str, schema: dict[str, Any]) -> None:
    """Require strict JSON text to parse and satisfy a Draft 2020-12 schema."""
    try:
        instance = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_number,
        )
    except (json.JSONDecodeError, ValueError, RecursionError):
        raise StructuredOutputValidationError(("$: invalid JSON",)) from None

    validator = Draft202012Validator(schema)
    try:
        errors = _first_items(validator.iter_errors(instance), _MAX_REPORTED_ERRORS + 1)
    except (TypeError, RecursionError, OverflowError) as error:
        raise StructuredOutputValidationError(("$ : JSON Schema validation failed",)) from error

    issues = tuple(_format_issue(error) for error in errors[:_MAX_REPORTED_ERRORS])
    if issues:
        if len(errors) > _MAX_REPORTED_ERRORS:
            issues += ("Additional schema violations were omitted.",)
        raise StructuredOutputValidationError(issues)


def _reject_duplicate_keys(pairs: Iterable[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key.")
        result[key] = value
    return result


def _reject_non_finite_number(value: str) -> None:
    raise ValueError(f"Non-finite JSON number is not allowed: {value}.")


def _first_items(values: Iterable[ValidationError], limit: int) -> list[ValidationError]:
    result: list[ValidationError] = []
    for value in values:
        result.append(value)
        if len(result) >= limit:
            break
    return result


def _format_issue(error: ValidationError) -> str:
    path = "/" + "/".join(
        str(part).replace("~", "~0").replace("/", "~1") for part in error.absolute_path
    )
    issue = f"{path if error.absolute_path else '$'}: {error.validator or 'schema'}"
    return issue[:256]
