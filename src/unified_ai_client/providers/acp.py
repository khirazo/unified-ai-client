"""Asynchronous text generation through an ACP agent subprocess."""

import asyncio
import json
import math
from collections.abc import Mapping
from pathlib import Path

import acp

from unified_ai_client.errors import (
    AuthenticationError,
    ConfigurationError,
    ProviderError,
    UnsupportedFeatureError,
)
from unified_ai_client.models import GenerationRequest, GenerationResponse
from unified_ai_client.structured_retry import (
    generate_with_json_schema_repair,
    validate_repair_limit,
)


class _ClientCallbacks:
    """Collect ACP text updates and reject permission requests by default."""

    def __init__(self) -> None:
        self.text_parts: list[str] = []

    async def session_update(self, session_id: str, update: object, **kwargs: object) -> None:
        del session_id, kwargs
        if getattr(update, "session_update", None) != "agent_message_chunk":
            return
        content = getattr(update, "content", None)
        text = getattr(content, "text", None)
        if isinstance(text, str):
            self.text_parts.append(text)

    async def request_permission(
        self,
        options: list[object],
        session_id: str,
        tool_call: object,
        **kwargs: object,
    ) -> acp.RequestPermissionResponse:
        del options, session_id, tool_call, kwargs
        return acp.RequestPermissionResponse.model_validate(
            {"outcome": {"outcome": "cancelled"}}
        )


class AcpClient:
    """Generate text through an ACP agent, reusing each session for schema repairs."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: str | Path,
        env: Mapping[str, str] | None = None,
        timeout_seconds: float = 300.0,
        json_schema_max_retries: int = 2,
    ) -> None:
        if not isinstance(command, list) or not command or not all(
            isinstance(part, str) and part for part in command
        ):
            raise ConfigurationError("command must be a non-empty list of strings.")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ConfigurationError("timeout_seconds must be a finite positive number.")
        validate_repair_limit(json_schema_max_retries, setting_name="json_schema_max_retries")

        workspace = Path(cwd).expanduser().resolve()
        if not workspace.is_dir():
            raise ConfigurationError("cwd must be an existing directory.")
        if env is not None and not all(
            isinstance(key, str) and isinstance(value, str) for key, value in env.items()
        ):
            raise ConfigurationError("env must contain only string keys and values.")

        self._command = tuple(command)
        self._cwd = workspace
        self._env = dict(env or {})
        self._timeout_seconds = timeout_seconds
        self._json_schema_max_retries = json_schema_max_retries
        self._closed = False

    def __repr__(self) -> str:
        return f"AcpClient(command={self._command[0]!r}, cwd={str(self._cwd)!r})"

    async def __aenter__(self) -> "AcpClient":
        self._ensure_open()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Mark the adapter closed; subprocesses are scoped to individual requests."""
        self._closed = True

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        """Return a completed ACP response, hiding invalid structured-output attempts."""
        self._ensure_open()
        try:
            async with asyncio.timeout(self._timeout_seconds):
                return await self._generate_request(request)
        except TimeoutError as error:
            raise ProviderError("The ACP request timed out.") from error
        except acp.RequestError as error:
            if error.code == acp.RequestError.auth_required().code:
                raise AuthenticationError("The ACP agent requires authentication.") from error
            raise ProviderError("The ACP agent rejected the request.") from error
        except (OSError, RuntimeError) as error:
            raise ProviderError("Could not communicate with the ACP agent.") from error

    async def _generate_request(self, request: GenerationRequest) -> GenerationResponse:
        async with acp.spawn_stdio_transport(
            self._command[0],
            *self._command[1:],
            env=self._env,
            cwd=self._cwd,
            stderr=asyncio.subprocess.DEVNULL,
        ) as (reader, writer, _process):
            callbacks = _ClientCallbacks()
            connection = acp.connect_to_agent(callbacks, writer, reader)
            try:
                await connection.initialize(
                    protocol_version=1,
                    client_capabilities={},
                    client_info={"name": "unified-ai-client", "version": "0.0.0"},
                )
                session = await connection.new_session(cwd=str(self._cwd), mcp_servers=[])
                await self._select_model(connection, session, request.model)

                attempt_count = 0

                async def generate_attempt(
                    attempt_request: GenerationRequest,
                ) -> GenerationResponse:
                    nonlocal attempt_count
                    if attempt_count == 0:
                        prompt_text = _initial_prompt(attempt_request)
                    else:
                        prompt_text = attempt_request.messages[-1].content
                    attempt_count += 1
                    callbacks.text_parts.clear()
                    result = await connection.prompt(
                        [acp.text_block(prompt_text)],
                        session_id=session.session_id,
                    )
                    # The SDK dispatches session/update callbacks on supervised tasks.
                    await asyncio.sleep(0)
                    stop_reason = getattr(result.stop_reason, "value", result.stop_reason)
                    return GenerationResponse(
                        text="".join(callbacks.text_parts),
                        finish_reason=str(stop_reason),
                    )

                return await generate_with_json_schema_repair(
                    request,
                    generate_attempt,
                    max_retries=self._json_schema_max_retries,
                )
            finally:
                await connection.close()

    @staticmethod
    async def _select_model(
        connection: acp.Agent,
        session: acp.NewSessionResponse,
        model: str,
    ) -> None:
        model_state = session.models
        if model_state is None:
            raise UnsupportedFeatureError(
                "The ACP agent does not advertise selectable models."
            )
        current_model = model_state.current_model_id
        available_ids = {available_model.model_id for available_model in model_state.available_models}
        if model == current_model:
            return
        if model not in available_ids:
            raise UnsupportedFeatureError("The requested model is unavailable from the ACP agent.")
        await connection.set_session_model(session.session_id, model)

    def _ensure_open(self) -> None:
        if self._closed:
            raise ConfigurationError("The ACP client is closed.")


def _initial_prompt(request: GenerationRequest) -> str:
    messages = "\n\n".join(
        f"{message.role.upper()}:\n{message.content}" for message in request.messages
    )
    if request.json_schema is None:
        return messages
    schema = json.dumps(request.json_schema.schema, ensure_ascii=False, separators=(",", ":"))
    return (
        f"{messages}\n\nReturn only one JSON document conforming to this JSON Schema:\n{schema}"
    )
