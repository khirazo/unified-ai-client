"""Asynchronous text generation through an ACP agent subprocess."""

import asyncio
import json
import math
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import acp

from unified_ai_client.errors import (
    AuthenticationError,
    ConfigurationError,
    ProviderError,
    UnsupportedFeatureError,
)
from unified_ai_client.models import (
    GenerationCompleted,
    GenerationRequest,
    GenerationResponse,
    TextDelta,
)
from unified_ai_client.structured_retry import (
    generate_with_json_schema_repair,
    validate_repair_limit,
)
from unified_ai_client.tool_calls import parse_application_tool_call


class _ClientCallbacks:
    """Collect ACP text updates and apply the configured permission policy."""

    def __init__(self, permission_policy: "AcpPermissionPolicy") -> None:
        self.permission_policy = permission_policy
        self.text_parts: list[str] = []
        self.text_queue: asyncio.Queue[str] | None = None
        self.mode_updates: dict[str, str] = {}
        self.config_updates: dict[str, list[object]] = {}

    async def session_update(self, session_id: str, update: object, **kwargs: object) -> None:
        del kwargs
        update_kind = getattr(update, "session_update", None)
        if update_kind == "current_mode_update":
            mode_id = getattr(update, "current_mode_id", None)
            if isinstance(mode_id, str):
                self.mode_updates[session_id] = mode_id
            return
        if update_kind == "config_option_update":
            options = getattr(update, "config_options", None)
            if isinstance(options, list):
                self.config_updates[session_id] = options
            return
        if update_kind != "agent_message_chunk":
            return
        content = getattr(update, "content", None)
        text = getattr(content, "text", None)
        if isinstance(text, str):
            self.text_parts.append(text)
            if self.text_queue is not None:
                self.text_queue.put_nowait(text)

    async def request_permission(
        self,
        options: list[object],
        session_id: str,
        tool_call: object,
        **kwargs: object,
    ) -> acp.RequestPermissionResponse:
        del session_id, tool_call, kwargs
        if self.permission_policy is AcpPermissionPolicy.ALLOW_ONCE:
            for option in options:
                if (
                    getattr(option, "kind", None) == "allow_once"
                    and isinstance(getattr(option, "option_id", None), str)
                    and option.option_id
                ):
                    return acp.RequestPermissionResponse.model_validate(
                        {"outcome": {"outcome": "selected", "optionId": option.option_id}}
                    )
        return acp.RequestPermissionResponse.model_validate(
            {"outcome": {"outcome": "cancelled"}}
        )


class AcpPermissionPolicy(str, Enum):
    """Permission response policy for ACP agent-native requests."""

    DENY = "deny"
    ALLOW_ONCE = "allow_once"


@dataclass(frozen=True, slots=True)
class AcpOption:
    """One model, mode, or effort value advertised by an ACP agent."""

    value: str
    display_name: str


@dataclass(frozen=True, slots=True)
class AcpDiscovery:
    """Options advertised by one newly created ACP session."""

    models: tuple[AcpOption, ...] | None
    modes: tuple[AcpOption, ...] | None
    efforts: tuple[AcpOption, ...] | None


class AcpClient:
    """Generate text through an ACP agent, reusing each session for schema repairs."""

    def __init__(
        self,
        command: list[str],
        *,
        cwd: str | Path,
        env: Mapping[str, str] | None = None,
        mode: str | None = None,
        effort: str | None = None,
        router_model: str | None = None,
        permission_policy: AcpPermissionPolicy = AcpPermissionPolicy.DENY,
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
        for name, value in (("mode", mode), ("effort", effort), ("router_model", router_model)):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ConfigurationError(f"{name} must be a non-empty string or None.")
        if not isinstance(permission_policy, AcpPermissionPolicy):
            raise ConfigurationError("permission_policy must be an AcpPermissionPolicy value.")

        self._command = tuple(command)
        self._cwd = workspace
        self._env = dict(env or {})
        self._mode = mode
        self._effort = effort
        self._router_model = router_model
        self._permission_policy = permission_policy
        self._timeout_seconds = timeout_seconds
        self._json_schema_max_retries = json_schema_max_retries
        self._closed = False
        self._workers: set["AcpWorker"] = set()

    def __repr__(self) -> str:
        return f"AcpClient(command={self._command[0]!r}, cwd={str(self._cwd)!r})"

    async def __aenter__(self) -> "AcpClient":
        self._ensure_open()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close this adapter and all reusable workers created by it."""
        if self._closed:
            return
        self._closed = True
        for worker in tuple(self._workers):
            await worker.aclose()

    async def discover(self) -> AcpDiscovery:
        """Start a temporary ACP session and return only safe selectable options."""
        self._ensure_open()
        try:
            async with asyncio.timeout(self._timeout_seconds):
                async with self._agent_transport() as (reader, writer):
                    connection = acp.connect_to_agent(
                        _ClientCallbacks(self._permission_policy), writer, reader
                    )
                    try:
                        await connection.initialize(
                            protocol_version=1,
                            client_capabilities={},
                            client_info={"name": "unified-ai-client", "version": "0.0.0"},
                        )
                        session = await connection.new_session(
                            cwd=str(self._cwd),
                            mcp_servers=[],
                        )
                        return _discovery_from_session(self, session)
                    finally:
                        await connection.close()
        except TimeoutError as error:
            raise ProviderError("The ACP discovery request timed out.") from error
        except acp.RequestError as error:
            if error.code == acp.RequestError.auth_required().code:
                raise AuthenticationError("The ACP agent requires authentication.") from error
            raise ProviderError("The ACP agent rejected the discovery request.") from error
        except (OSError, RuntimeError) as error:
            raise ProviderError("Could not communicate with the ACP agent.") from error

    async def list_models(self) -> tuple[AcpOption, ...]:
        """List selectable models advertised by the ACP agent."""
        options = (await self.discover()).models
        if options is None:
            raise UnsupportedFeatureError("The ACP agent does not advertise selectable models.")
        return options

    async def list_modes(self) -> tuple[AcpOption, ...]:
        """List selectable modes advertised by the ACP agent."""
        options = (await self.discover()).modes
        if options is None:
            raise UnsupportedFeatureError("The ACP agent does not advertise session modes.")
        return options

    async def list_efforts(self) -> tuple[AcpOption, ...]:
        """List thought-level choices advertised by the ACP agent."""
        options = (await self.discover()).efforts
        if options is None:
            raise UnsupportedFeatureError("The ACP agent does not advertise effort options.")
        return options

    def open_worker(self) -> "AcpWorker":
        """Create an optional worker that reuses one process and connection."""
        self._ensure_open()
        worker = AcpWorker(self)
        self._workers.add(worker)
        return worker

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        """Return a completed ACP response, hiding invalid structured-output attempts."""
        self._ensure_open()
        self._ensure_request_supported(request)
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

    async def stream(
        self,
        request: GenerationRequest,
    ) -> AsyncGenerator[GenerationCompleted | TextDelta, None]:
        """Yield ACP text updates and a completion event for unconstrained requests."""
        self._ensure_open()
        self._ensure_request_supported(request)
        if request.json_schema is not None:
            raise UnsupportedFeatureError(
                "JSON Schema-constrained ACP requests are not supported in streaming mode."
            )
        if request.tools or any(
            message.role == "tool" or message.tool_calls for message in request.messages
        ):
            raise UnsupportedFeatureError("ACP application tool calls are not supported in streaming mode.")
        try:
            async with asyncio.timeout(self._timeout_seconds):
                async with self._agent_transport() as (reader, writer):
                    callbacks = _ClientCallbacks(self._permission_policy)
                    connection = acp.connect_to_agent(callbacks, writer, reader)
                    prompt_task: asyncio.Task[acp.PromptResponse] | None = None
                    queue_task: asyncio.Task[str] | None = None
                    try:
                        await connection.initialize(
                            protocol_version=1,
                            client_capabilities={},
                            client_info={"name": "unified-ai-client", "version": "0.0.0"},
                        )
                        session = await connection.new_session(
                            cwd=str(self._cwd),
                            mcp_servers=[],
                        )
                        await self._apply_session_options(connection, callbacks, session, request)
                        text_queue: asyncio.Queue[str] = asyncio.Queue()
                        callbacks.text_queue = text_queue
                        prompt_task = asyncio.create_task(
                            connection.prompt(
                                [acp.text_block(_initial_prompt(request))],
                                session_id=session.session_id,
                            )
                        )
                        queue_task = asyncio.create_task(text_queue.get())
                        while True:
                            done, _pending = await asyncio.wait(
                                {prompt_task, queue_task},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if queue_task in done:
                                text = queue_task.result()
                                if text:
                                    yield TextDelta(text)
                                queue_task = asyncio.create_task(text_queue.get())
                            if prompt_task in done:
                                # The SDK dispatches notifications independently of responses.
                                await asyncio.sleep(0)
                                while not text_queue.empty():
                                    text = text_queue.get_nowait()
                                    if text:
                                        yield TextDelta(text)
                                result = await prompt_task
                                stop_reason = getattr(
                                    result.stop_reason,
                                    "value",
                                    result.stop_reason,
                                )
                                yield GenerationCompleted(str(stop_reason))
                                break
                    finally:
                        callbacks.text_queue = None
                        if queue_task is not None and not queue_task.done():
                            queue_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await queue_task
                        if prompt_task is not None and not prompt_task.done():
                            prompt_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await prompt_task
                        await connection.close()
        except TimeoutError as error:
            raise ProviderError("The ACP stream timed out.") from error
        except acp.RequestError as error:
            if error.code == acp.RequestError.auth_required().code:
                raise AuthenticationError("The ACP agent requires authentication.") from error
            raise ProviderError("The ACP agent rejected the request.") from error
        except (OSError, RuntimeError) as error:
            raise ProviderError("Could not communicate with the ACP agent.") from error

    async def _generate_request(self, request: GenerationRequest) -> GenerationResponse:
        async with self._agent_transport() as (reader, writer):
            callbacks = _ClientCallbacks(self._permission_policy)
            connection = acp.connect_to_agent(callbacks, writer, reader)
            try:
                await connection.initialize(
                    protocol_version=1,
                    client_capabilities={},
                    client_info={"name": "unified-ai-client", "version": "0.0.0"},
                )
                session = await connection.new_session(cwd=str(self._cwd), mcp_servers=[])
                await self._apply_session_options(connection, callbacks, session, request)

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
                        **_response_fields(
                            attempt_request,
                            "".join(callbacks.text_parts),
                            str(stop_reason),
                        )
                    )

                return await generate_with_json_schema_repair(
                    request,
                    generate_attempt,
                    max_retries=self._json_schema_max_retries,
                )
            finally:
                await connection.close()

    @asynccontextmanager
    async def _agent_transport(self) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
        job = None
        reader_drain: asyncio.Task[bytes] | None = None
        command = self._command
        if sys.platform == "win32":
            from unified_ai_client.providers._windows_job import WindowsProcessJob

            job = WindowsProcessJob()
            helper = Path(__file__).with_name("_windows_job_child.py")
            command = (sys.executable, str(helper), job.name, *self._command)
        try:
            async with acp.spawn_stdio_transport(
                command[0],
                *command[1:],
                env=self._env,
                cwd=self._cwd,
                stderr=asyncio.subprocess.DEVNULL,
                shutdown_timeout=0.1 if job is not None else 2.0,
            ) as (reader, writer, _process):
                try:
                    if job is not None:
                        ready = await asyncio.wait_for(reader.readline(), timeout=30.0)
                        if ready != b"UNIFIED_AI_CLIENT_WINDOWS_JOB_READY\n":
                            raise ProviderError("Could not initialize Windows ACP process cleanup.")
                    yield reader, writer
                finally:
                    reader_drain = asyncio.create_task(reader.read())
        finally:
            try:
                if reader_drain is not None:
                    with suppress(Exception):
                        await reader_drain
            finally:
                if job is not None:
                    job.close()

    async def _apply_session_options(
        self,
        connection: acp.Agent,
        callbacks: _ClientCallbacks,
        session: acp.NewSessionResponse,
        request: GenerationRequest,
    ) -> None:
        config_options = session.config_options
        if self._mode is not None:
            mode_selector = _find_config_selector(config_options, "mode")
            if mode_selector is not None:
                config_options = await _set_config_option(
                    connection, session.session_id, config_options, "mode", self._mode
                )
            else:
                state = session.modes
                if state is None or self._mode not in {item.id for item in state.available_modes}:
                    raise UnsupportedFeatureError("The requested ACP mode is unavailable.")
                if self._mode != state.current_mode_id:
                    await connection.set_session_mode(self._mode, session.session_id)
                    await asyncio.sleep(0)
                    if callbacks.mode_updates.get(session.session_id) != self._mode:
                        raise ProviderError("The ACP agent did not confirm the requested mode.")
                    config_options = callbacks.config_updates.get(session.session_id, config_options)

        model_selector = _find_config_selector(config_options, "model")
        model_state = session.models
        has_model_selector = model_selector is not None or model_state is not None
        if self._router_model is not None:
            if has_model_selector:
                raise ConfigurationError("router_model conflicts with an advertised model selector.")
            if request.model != self._router_model:
                raise UnsupportedFeatureError("The requested model does not match router_model.")
        elif model_selector is not None:
            config_options = await _set_config_option(
                connection, session.session_id, config_options, "model", request.model
            )
        elif model_state is not None:
            await self._select_model(connection, session, request.model)
        else:
            raise UnsupportedFeatureError("The ACP agent does not advertise selectable models.")

        effort = request.effort if request.effort is not None else self._effort
        if effort is not None:
            if _find_config_selector(config_options, "thought_level") is None:
                raise UnsupportedFeatureError("The ACP agent does not advertise effort options.")
            await _set_config_option(
                connection, session.session_id, config_options, "thought_level", effort
            )

    @staticmethod
    async def _select_model(
        connection: acp.Agent,
        session: acp.NewSessionResponse,
        model: str,
    ) -> None:
        model_state = session.models
        if model_state is None:
            raise UnsupportedFeatureError("The ACP agent does not advertise selectable models.")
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

    @staticmethod
    def _ensure_request_supported(request: GenerationRequest) -> None:
        if request.temperature is not None or request.max_tokens is not None or request.stop is not None:
            raise UnsupportedFeatureError(
                "The ACP adapter does not support OpenAI-compatible request controls."
            )


class AcpWorker:
    """Reuse an ACP process and connection while isolating every operation in a new session."""

    def __init__(self, client: AcpClient) -> None:
        self._client = client
        self._transport: object | None = None
        self._connection: acp.Agent | None = None
        self._callbacks: _ClientCallbacks | None = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._unusable = False
        self._active_task: asyncio.Task[object] | None = None

    async def __aenter__(self) -> "AcpWorker":
        async with self._lock:
            return await self._start()

    async def _start(self) -> "AcpWorker":
        self._client._ensure_open()
        if self._closed or self._unusable:
            raise ConfigurationError("The ACP worker is closed or unusable.")
        if self._connection is not None:
            raise ConfigurationError("The ACP worker is already started.")
        transport = self._client._agent_transport()
        try:
            reader, writer = await transport.__aenter__()
            self._transport = transport
            callbacks = _ClientCallbacks(self._client._permission_policy)
            connection = acp.connect_to_agent(callbacks, writer, reader)
            await connection.initialize(
                protocol_version=1,
                client_capabilities={},
                client_info={"name": "unified-ai-client", "version": "0.0.0"},
            )
            self._callbacks = callbacks
            self._connection = connection
            return self
        except acp.RequestError as error:
            self._closed = True
            self._client._workers.discard(self)
            await self._close_transport()
            if error.code == acp.RequestError.auth_required().code:
                raise AuthenticationError("The ACP agent requires authentication.") from error
            raise ProviderError("The ACP agent rejected worker initialization.") from error
        except (OSError, RuntimeError) as error:
            self._closed = True
            self._client._workers.discard(self)
            await self._close_transport()
            raise ProviderError("Could not initialize the ACP worker.") from error
        except BaseException:
            self._closed = True
            self._client._workers.discard(self)
            await self._close_transport()
            raise

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the persistent connection and agent process owned by this worker."""
        active_task = self._active_task
        current_task = asyncio.current_task()
        if active_task is not None and active_task is not current_task and not active_task.done():
            active_task.cancel()
            await _cancel_and_consume_task(active_task)
        async with self._lock:
            await self._close_resources()

    async def _close_resources(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._client._workers.discard(self)
        connection, self._connection = self._connection, None

        async def close_connection_and_transport() -> None:
            try:
                if connection is not None:
                    await connection.close()
            finally:
                await self._close_transport()

        await _finish_cleanup(close_connection_and_transport())

    async def discover(self) -> AcpDiscovery:
        """Discover ACP capabilities on this worker's persistent connection."""
        self._ensure_open()
        async with self._operation_lock():
            try:
                async with asyncio.timeout(self._client._timeout_seconds):
                    connection = self._require_connection()
                    session = await _owned_new_session(connection, self._client._cwd)
                    return _discovery_from_session(self._client, session)
            except TimeoutError as error:
                await self._mark_unusable()
                raise ProviderError(
                    "The ACP worker discovery request timed out and the worker was closed."
                ) from error
            except acp.RequestError as error:
                await self._mark_unusable()
                if error.code == acp.RequestError.auth_required().code:
                    raise AuthenticationError("The ACP agent requires authentication.") from error
                raise ProviderError("The ACP agent rejected the worker discovery request.") from error
            except (OSError, RuntimeError) as error:
                await self._mark_unusable()
                raise ProviderError("Could not communicate with the ACP worker.") from error
            except asyncio.CancelledError:
                await self._mark_unusable()
                raise

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        """Run one isolated generation session on the persistent ACP connection."""
        self._ensure_open()
        self._client._ensure_request_supported(request)
        async with self._operation_lock():
            try:
                async with asyncio.timeout(self._client._timeout_seconds):
                    return await self._generate_session(request)
            except TimeoutError as error:
                await self._mark_unusable()
                raise ProviderError("The ACP worker request timed out and the worker was closed.") from error
            except acp.RequestError as error:
                await self._mark_unusable()
                if error.code == acp.RequestError.auth_required().code:
                    raise AuthenticationError("The ACP agent requires authentication.") from error
                raise ProviderError("The ACP agent rejected the worker request.") from error
            except (OSError, RuntimeError) as error:
                await self._mark_unusable()
                raise ProviderError("Could not communicate with the ACP worker.") from error
            except ProviderError:
                await self._mark_unusable()
                raise
            except asyncio.CancelledError:
                await self._mark_unusable()
                raise

    async def stream(
        self, request: GenerationRequest
    ) -> AsyncGenerator[GenerationCompleted | TextDelta, None]:
        """Stream one isolated operation; an interrupted turn closes the worker."""
        self._ensure_open()
        self._client._ensure_request_supported(request)
        if request.json_schema is not None:
            raise UnsupportedFeatureError(
                "JSON Schema-constrained ACP requests are not supported in streaming mode."
            )
        if request.tools or any(
            message.role == "tool" or message.tool_calls for message in request.messages
        ):
            raise UnsupportedFeatureError("ACP application tool calls are not supported in streaming mode.")
        async with self._operation_lock():
            connection = self._require_connection()
            callbacks = self._require_callbacks()
            prompt_task: asyncio.Task[acp.PromptResponse] | None = None
            queue_task: asyncio.Task[str] | None = None
            completed = False
            try:
                async with asyncio.timeout(self._client._timeout_seconds):
                    session = await _owned_new_session(connection, self._client._cwd)
                    await self._client._apply_session_options(connection, callbacks, session, request)
                    text_queue: asyncio.Queue[str] = asyncio.Queue()
                    callbacks.text_parts.clear()
                    callbacks.text_queue = text_queue
                    prompt_task = asyncio.create_task(
                        connection.prompt(
                            [acp.text_block(_initial_prompt(request))],
                            session_id=session.session_id,
                        )
                    )
                    queue_task = asyncio.create_task(text_queue.get())
                    while True:
                        done, _pending = await asyncio.wait(
                            {prompt_task, queue_task}, return_when=asyncio.FIRST_COMPLETED
                        )
                        if queue_task in done:
                            text = queue_task.result()
                            if text:
                                yield TextDelta(text)
                            queue_task = asyncio.create_task(text_queue.get())
                        if prompt_task in done:
                            await asyncio.sleep(0)
                            while not text_queue.empty():
                                text = text_queue.get_nowait()
                                if text:
                                    yield TextDelta(text)
                            result = await prompt_task
                            reason = getattr(result.stop_reason, "value", result.stop_reason)
                            yield GenerationCompleted(str(reason))
                            completed = True
                            break
            except TimeoutError as error:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise ProviderError("The ACP worker stream timed out and the worker was closed.") from error
            except acp.RequestError as error:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                if error.code == acp.RequestError.auth_required().code:
                    raise AuthenticationError("The ACP agent requires authentication.") from error
                raise ProviderError("The ACP agent rejected the worker stream request.") from error
            except (OSError, RuntimeError) as error:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise ProviderError("Could not communicate with the ACP worker.") from error
            except ProviderError:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise
            except asyncio.CancelledError:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise
            finally:
                async def cleanup_stream() -> None:
                    callbacks.text_queue = None
                    await _cancel_and_consume_tasks(queue_task, prompt_task)
                    if not completed:
                        await self._mark_unusable()

                await _finish_cleanup(cleanup_stream())

    async def _generate_session(self, request: GenerationRequest) -> GenerationResponse:
        connection = self._require_connection()
        callbacks = self._require_callbacks()
        session = await _owned_new_session(connection, self._client._cwd)
        await self._client._apply_session_options(connection, callbacks, session, request)
        attempt_count = 0

        async def generate_attempt(attempt_request: GenerationRequest) -> GenerationResponse:
            nonlocal attempt_count
            prompt_text = (
                _initial_prompt(attempt_request)
                if attempt_count == 0
                else attempt_request.messages[-1].content
            )
            attempt_count += 1
            callbacks.text_parts.clear()
            result = await _owned_prompt(
                connection,
                [acp.text_block(prompt_text)],
                session.session_id,
            )
            await asyncio.sleep(0)
            reason = getattr(result.stop_reason, "value", result.stop_reason)
            return GenerationResponse(
                **_response_fields(attempt_request, "".join(callbacks.text_parts), str(reason))
            )

        return await generate_with_json_schema_repair(
            request,
            generate_attempt,
            max_retries=self._client._json_schema_max_retries,
        )

    async def _mark_unusable(self) -> None:
        self._unusable = True
        await self._close_resources()

    async def _close_transport(self) -> None:
        transport, self._transport = self._transport, None
        if transport is not None:
            await transport.__aexit__(None, None, None)

    @asynccontextmanager
    async def _operation_lock(self) -> AsyncIterator[None]:
        async with self._lock:
            self._ensure_open()
            self._active_task = asyncio.current_task()
            try:
                yield
            finally:
                self._active_task = None

    def _require_connection(self) -> acp.Agent:
        self._ensure_open()
        if self._connection is None:
            raise ConfigurationError("The ACP worker has not been started.")
        return self._connection

    def _require_callbacks(self) -> _ClientCallbacks:
        if self._callbacks is None:
            raise ConfigurationError("The ACP worker has not been started.")
        return self._callbacks

    def _ensure_open(self) -> None:
        self._client._ensure_open()
        if self._closed or self._unusable:
            raise ConfigurationError("The ACP worker is closed or unusable.")



def _discovery_from_session(client: AcpClient, session: acp.NewSessionResponse) -> AcpDiscovery:
    models = None
    if session.models is not None:
        models = tuple(
            AcpOption(item.model_id, item.name)
            for item in session.models.available_models
        )
    model_config = _config_options(session.config_options, "model")
    if model_config is not None:
        models = model_config
    if client._router_model is not None:
        if models is not None:
            raise UnsupportedFeatureError(
                "router_model conflicts with an advertised ACP model selector."
            )
        models = (AcpOption(client._router_model, "Configured router model"),)
    modes = None
    if session.modes is not None:
        modes = tuple(AcpOption(item.id, item.name) for item in session.modes.available_modes)
    efforts = _config_options(session.config_options, "thought_level")
    config_modes = _config_options(session.config_options, "mode")
    if config_modes is not None:
        modes = config_modes
    return AcpDiscovery(models, modes, efforts)


async def _owned_prompt(
    connection: acp.Agent,
    prompt: list[acp.PromptRequest],
    session_id: str,
) -> acp.PromptResponse:
    task = asyncio.create_task(connection.prompt(prompt, session_id=session_id))
    try:
        return await task
    finally:
        await _cancel_and_consume_tasks(task)


async def _owned_new_session(
    connection: acp.Agent,
    cwd: Path,
) -> acp.NewSessionResponse:
    task = asyncio.create_task(connection.new_session(cwd=str(cwd), mcp_servers=[]))
    try:
        return await task
    finally:
        await _cancel_and_consume_tasks(task)


async def _cancel_and_consume_tasks(*tasks: asyncio.Task[object] | None) -> None:
    active_tasks = [task for task in tasks if task is not None]
    for task in active_tasks:
        if not task.done():
            task.cancel()

    async def consume() -> None:
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)

    await _finish_cleanup(consume())


async def _cancel_and_consume_task(task: asyncio.Task[object]) -> None:
    await _cancel_and_consume_tasks(task)


async def _finish_cleanup(cleanup: Awaitable[object]) -> None:
    task = asyncio.ensure_future(cleanup)
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.done():
                interrupted = True
        except BaseException:
            break
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except BaseException:
        if interrupted:
            raise asyncio.CancelledError
        raise
    if interrupted:
        raise asyncio.CancelledError


def _initial_prompt(request: GenerationRequest) -> str:
    if request.tools:
        history: list[dict[str, object]] = []
        for message in request.messages:
            item: dict[str, object] = {"role": message.role}
            if message.tool_calls:
                call = message.tool_calls[0]
                item["tool_call"] = {
                    "id": call.id,
                    "name": call.name,
                    "arguments": call.arguments,
                }
            else:
                item["content"] = message.content
                if message.role == "tool":
                    item["tool_call_id"] = message.tool_call_id
            history.append(item)
        tool_payload = [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for tool in request.tools
        ]
        encoded_tools = json.dumps(tool_payload, ensure_ascii=True, allow_nan=False)
        encoded_history = json.dumps(history, ensure_ascii=True, allow_nan=False)
        if len(encoded_tools.encode("utf-8")) + len(encoded_history.encode("utf-8")) > 1024 * 1024:
            raise ConfigurationError("ACP tool prompt exceeds the 1 MiB limit.")
        encoded_tools = encoded_tools.replace("<", "\\u003c").replace(">", "\\u003e")
        encoded_history = encoded_history.replace("<", "\\u003c").replace(">", "\\u003e")
        if request.tool_choice == "auto":
            policy = (
                "The following tool definitions and conversation are JSON data. "
                "Do not execute application tools. If one is needed, return exactly one call as "
                "<tool_call> followed by a JSON object with name and arguments, then </tool_call>. "
                "Otherwise answer normally."
            )
        else:
            policy = "No application tools are available for this response. Answer normally."
        messages = (
            f"{policy}\nTool definitions:\n{encoded_tools}\nConversation:\n{encoded_history}"
        )
    else:
        messages = "\n\n".join(
            f"{message.role.upper()}:\n{message.content}" for message in request.messages
        )
    if request.json_schema is None:
        return messages
    schema = json.dumps(request.json_schema.schema, ensure_ascii=False, separators=(",", ":"))
    return (
        f"{messages}\n\nReturn only one JSON document conforming to this JSON Schema:\n{schema}"
    )


def _config_options(options: object, category: str) -> tuple[AcpOption, ...] | None:
    if not isinstance(options, list):
        return None
    for item in options:
        selector = getattr(item, "root", item)
        if getattr(selector, "category", None) != category:
            continue
        result: list[AcpOption] = []
        for choice in getattr(selector, "options", ()):
            choices = (choice,) if isinstance(getattr(choice, "value", None), str) else getattr(
                choice, "options", ()
            )
            for value in choices:
                option_value = getattr(value, "value", None)
                display_name = getattr(value, "name", None)
                if isinstance(option_value, str) and isinstance(display_name, str):
                    result.append(AcpOption(option_value, display_name))
        return tuple(result)
    return None


def _find_config_selector(options: object, category: str) -> object | None:
    if not isinstance(options, list):
        return None
    for item in options:
        selector = getattr(item, "root", item)
        if getattr(selector, "category", None) == category:
            return selector
    return None


async def _set_config_option(
    connection: acp.Agent,
    session_id: str,
    options: object,
    category: str,
    value: str,
) -> list[object]:
    selector = _find_config_selector(options, category)
    available = _config_options(options, category)
    if selector is None or available is None or value not in {item.value for item in available}:
        raise UnsupportedFeatureError(f"The requested ACP {category} is unavailable.")
    if getattr(selector, "current_value", None) == value:
        return list(options) if isinstance(options, list) else []
    config_id = getattr(selector, "id", None)
    if not isinstance(config_id, str) or not config_id:
        raise ProviderError("The ACP agent advertised an invalid configuration option.")
    result = await connection.set_config_option(config_id, session_id, value)
    updated_options = getattr(result, "config_options", None)
    if not isinstance(updated_options, list):
        raise ProviderError("The ACP agent did not return updated configuration options.")
    selected = _find_config_selector(updated_options, category)
    if getattr(selected, "current_value", None) != value:
        raise ProviderError(f"The ACP agent did not confirm the requested {category}.")
    return updated_options


def _response_fields(
    request: GenerationRequest,
    text: str,
    finish_reason: str,
) -> dict[str, object]:
    if not request.tools:
        return {"text": text, "finish_reason": finish_reason}
    tool_call = parse_application_tool_call(text, request.tools)
    if tool_call is None:
        return {"text": text, "finish_reason": finish_reason}
    if request.tool_choice == "none":
        raise ProviderError("The ACP agent returned a tool call when tool_choice was 'none'.")
    return {"text": "", "finish_reason": "tool_calls", "tool_calls": (tool_call,)}
