"""Bounded structured-output repair orchestration for conversational providers."""

from collections.abc import Awaitable, Callable

from unified_ai_client.errors import ConfigurationError, StructuredOutputValidationError
from unified_ai_client.models import GenerationRequest, GenerationResponse, Message
from unified_ai_client.structured_output import validate_structured_output

_DEFAULT_MAX_RETRIES = 2
_MAX_RETRIES = 10

GenerationAttempt = Callable[[GenerationRequest], Awaitable[GenerationResponse]]


def validate_repair_limit(max_retries: int, *, setting_name: str = "max_retries") -> None:
    """Validate the bounded retry count used by structured-output adapters."""
    if (
        not isinstance(max_retries, int)
        or isinstance(max_retries, bool)
        or not 0 <= max_retries <= _MAX_RETRIES
    ):
        raise ConfigurationError(f"{setting_name} must be an integer from 0 to {_MAX_RETRIES}.")


async def generate_with_json_schema_repair(
    request: GenerationRequest,
    generate_attempt: GenerationAttempt,
    *,
    max_retries: int = _DEFAULT_MAX_RETRIES,
) -> GenerationResponse:
    """Return a validated response, feeding bounded validation feedback into later attempts."""
    validate_repair_limit(max_retries)
    if request.json_schema is None:
        return await generate_attempt(request)

    attempt_request = request
    for attempt_number in range(1, max_retries + 2):
        response = await generate_attempt(attempt_request)
        try:
            validate_structured_output(response.text, request.json_schema.schema)
        except StructuredOutputValidationError as error:
            if attempt_number > max_retries:
                raise StructuredOutputValidationError(error.issues, attempts=attempt_number) from None
            attempt_request = _request_with_feedback(request, response.text, error.issues)
        else:
            return response

    raise AssertionError("The structured-output repair loop exited without a response.")


def _request_with_feedback(
    request: GenerationRequest,
    previous_output: str,
    issues: tuple[str, ...],
) -> GenerationRequest:
    messages = request.messages + (
        Message("assistant", previous_output),
        Message(
            "user",
            "The previous response did not satisfy the requested JSON Schema. "
            "Return a corrected response containing only the complete JSON document. "
            "Fix these validation issues:\n" + "\n".join(f"- {issue}" for issue in issues),
        ),
    )
    return GenerationRequest(
        model=request.model,
        messages=messages,
        json_schema=request.json_schema,
    )
