"""Structured JSON output parsing and schema validation contracts."""

import pytest

from unified_ai_client import (
    ConfigurationError,
    GenerationRequest,
    GenerationResponse,
    JsonSchemaFormat,
    Message,
    StructuredOutputValidationError,
)
from unified_ai_client.structured_retry import generate_with_json_schema_repair
from unified_ai_client.structured_output import validate_structured_output


def test_valid_json_matching_schema_is_accepted() -> None:
    schema = {"type": "object", "properties": {"label": {"type": "string"}}, "required": ["label"]}

    validate_structured_output('{"label":"ready"}', schema)


@pytest.mark.parametrize(
    "text",
    [
        '{"label":"ready",}',
        '{"label":"first","label":"second"}',
        '{"score":NaN}',
        '{"score":Infinity}',
    ],
)
def test_invalid_json_is_rejected(text: str) -> None:
    with pytest.raises(StructuredOutputValidationError) as exc_info:
        validate_structured_output(text, {"type": "object"})

    assert exc_info.value.issues == ("$: invalid JSON",)


def test_schema_violation_reports_path_without_response_value() -> None:
    secret_value = "private-response-value"
    schema = {
        "type": "object",
        "properties": {"token": {"type": "integer"}},
        "required": ["token"],
        "additionalProperties": False,
    }

    with pytest.raises(StructuredOutputValidationError) as exc_info:
        validate_structured_output('{"token":"private-response-value"}', schema)

    assert any("/token: type" in issue for issue in exc_info.value.issues)
    assert secret_value not in str(exc_info.value)
    assert secret_value not in " ".join(exc_info.value.issues)


def test_schema_validation_limits_reported_issue_count() -> None:
    schema = {
        "type": "object",
        "properties": {f"item_{index}": {"type": "integer"} for index in range(20)},
        "required": [f"item_{index}" for index in range(20)],
    }

    with pytest.raises(StructuredOutputValidationError) as exc_info:
        validate_structured_output("{}", schema)

    assert len(exc_info.value.issues) == 11
    assert exc_info.value.issues[-1] == "Additional schema violations were omitted."


def test_json_schema_format_rejects_invalid_schema() -> None:
    with pytest.raises(ConfigurationError, match="JSON Schema is invalid"):
        JsonSchemaFormat(name="invalid", schema={"type": "unknown-json-type"})


def test_json_schema_format_rejects_unsupported_dialect() -> None:
    with pytest.raises(ConfigurationError, match="must use Draft 2020-12"):
        JsonSchemaFormat(
            name="wrong-dialect",
            schema={"$schema": "https://json-schema.org/draft/2019-09/schema", "type": "object"},
        )


@pytest.mark.asyncio
async def test_repair_loop_returns_only_schema_valid_response() -> None:
    request = GenerationRequest(
        model="agent-model",
        messages=(Message("user", "Return a label."),),
        json_schema=JsonSchemaFormat(
            name="label",
            schema={"type": "object", "properties": {"label": {"type": "string"}}, "required": ["label"]},
        ),
    )
    responses = iter(("not-json", '{"label":"ready"}'))
    attempts: list[GenerationRequest] = []

    async def generate_attempt(attempt_request: GenerationRequest) -> GenerationResponse:
        attempts.append(attempt_request)
        return GenerationResponse(next(responses), "end_turn")

    response = await generate_with_json_schema_repair(request, generate_attempt)

    assert response.text == '{"label":"ready"}'
    assert len(attempts) == 2
    assert attempts[1].messages[:-2] == request.messages
    assert attempts[1].messages[-2].role == "assistant"
    assert attempts[1].messages[-2].content == "not-json"
    assert "invalid JSON" in attempts[1].messages[-1].content
    assert attempts[1].model == request.model
    assert attempts[1].json_schema == request.json_schema


@pytest.mark.asyncio
async def test_repair_loop_raises_after_maximum_attempts() -> None:
    request = GenerationRequest(
        model="agent-model",
        messages=(Message("user", "Return a label."),),
        json_schema=JsonSchemaFormat(name="object", schema={"type": "object"}),
    )
    attempt_count = 0

    async def generate_attempt(attempt_request: GenerationRequest) -> GenerationResponse:
        nonlocal attempt_count
        attempt_count += 1
        return GenerationResponse("still not JSON", "end_turn")

    with pytest.raises(StructuredOutputValidationError) as exc_info:
        await generate_with_json_schema_repair(request, generate_attempt, max_retries=2)

    assert attempt_count == 3
    assert exc_info.value.attempts == 3


@pytest.mark.asyncio
async def test_repair_loop_does_not_call_provider_for_invalid_retry_limit() -> None:
    request = GenerationRequest(
        model="agent-model",
        messages=(Message("user", "Return an object."),),
        json_schema=JsonSchemaFormat(name="object", schema={"type": "object"}),
    )

    async def generate_attempt(attempt_request: GenerationRequest) -> GenerationResponse:
        raise AssertionError("The provider should not be called.")

    with pytest.raises(ConfigurationError, match="max_retries"):
        await generate_with_json_schema_repair(request, generate_attempt, max_retries=11)
