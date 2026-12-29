"""Asynchronous text generation through an ACP agent subprocess."""

import asyncio
import json
import math
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import acp
from acp.connection import StreamDirection, StreamEvent

from unified_ai_client.errors import (
    AuthenticationError,
    ConfigurationError,
    ProviderError,
    StructuredOutputValidationError,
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

    def __init__(
        self,
        permission_policy: "AcpPermissionPolicy",
        permission_observer: "AcpPermissionObserver | None" = None,
        *,
        observer_context: str | None = None,
    ) -> None:
        self.permission_policy = permission_policy
        self.permission_observer = permission_observer
        self.observer_context = observer_context
        self.session_update_observer: AcpSessionUpdateObserver | None = None
        self.operation_task: asyncio.Task[object] | None = None
        self.text_parts: list[str] = []
        self.text_queue: asyncio.Queue[str] | None = None
        self.event_queue: asyncio.Queue[AcpSessionUpdate | TextDelta] | None = None
        self.raw_event_forwarding = False
        self.pending_updates = 0
        self.updates_idle = asyncio.Event()
        self.updates_idle.set()
        self.update_error: BaseException | None = None
        self.update_lock = asyncio.Lock()
        self.mode_updates: dict[str, str] = {}
        self.config_updates: dict[str, list[object]] = {}

    async def session_update(self, session_id: str, update: object, **kwargs: object) -> None:
        del kwargs
        self.pending_updates += 1
        self.updates_idle.clear()
        try:
            async with self.update_lock:
                event = AcpSessionUpdate(session_id, _session_update_json(update))
                update_kind = event.update.get("sessionUpdate")
                if update_kind == "current_mode_update":
                    mode_id = event.update.get("currentModeId")
                    if isinstance(mode_id, str):
                        self.mode_updates[session_id] = mode_id
                elif update_kind == "config_option_update":
                    options = getattr(update, "config_options", None)
                    if isinstance(options, list):
                        self.config_updates[session_id] = options

                if update_kind == "agent_message_chunk":
                    content = getattr(update, "content", None)
                    text = getattr(content, "text", None)
                    if isinstance(text, str):
                        self.text_parts.append(text)
                        if not self.raw_event_forwarding and self.text_queue is not None:
                            self.text_queue.put_nowait(text)
                if not self.raw_event_forwarding:
                    await self._forward_event(event)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.update_error = error
        finally:
            self.pending_updates -= 1
            if self.pending_updates == 0:
                self.updates_idle.set()

    async def forward_raw_session_update(
        self, session_id: str, update: Mapping[str, object]
    ) -> None:
        self.pending_updates += 1
        self.updates_idle.clear()
        try:
            async with self.update_lock:
                event = AcpSessionUpdate(session_id, _session_update_json(update))
                await self._forward_event(event)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.update_error = error
        finally:
            self.pending_updates -= 1
            if self.pending_updates == 0:
                self.updates_idle.set()

    async def _forward_event(self, event: "AcpSessionUpdate") -> None:
        if self.session_update_observer is not None:
            try:
                await self.session_update_observer(event)
            except asyncio.CancelledError:
                observer_task = asyncio.current_task()
                if observer_task is None or observer_task.cancelling() == 0:
                    operation_task = self.operation_task
                    if operation_task is not None and not operation_task.done():
                        operation_task.cancel()
                raise
            except Exception:
                # Optional diagnostics must not change generation success.
                pass
        if self.event_queue is not None:
            await self.event_queue.put(event)
            if event.update.get("sessionUpdate") == "agent_message_chunk":
                content = event.update.get("content")
                text = content.get("text") if isinstance(content, Mapping) else None
                if isinstance(text, str):
                    await self.event_queue.put(TextDelta(text))

    async def wait_for_updates(self) -> None:
        await self.updates_idle.wait()
        if self.update_error is not None:
            error, self.update_error = self.update_error, None
            if isinstance(error, asyncio.CancelledError):
                raise error
            raise ValueError("The ACP agent sent an invalid session update.") from None

    async def request_permission(
        self,
        options: list[object],
        session_id: str,
        tool_call: object,
        **kwargs: object,
    ) -> acp.RequestPermissionResponse:
        del session_id, tool_call, kwargs
        response: acp.RequestPermissionResponse
        selected_kind: str | None = None
        selected_id: str | None = None
        if self.permission_policy is AcpPermissionPolicy.ALLOW_ONCE:
            for option in options:
                if (
                    getattr(option, "kind", None) == "allow_once"
                    and isinstance(getattr(option, "option_id", None), str)
                    and option.option_id
                ):
                    selected_kind = "allow_once"
                    selected_id = option.option_id
                    break
        if selected_id is not None:
            response = acp.RequestPermissionResponse.model_validate(
                {"outcome": {"outcome": "selected", "optionId": selected_id}}
            )
            outcome = AcpPermissionOutcome.SELECTED
        else:
            response = acp.RequestPermissionResponse.model_validate(
                {"outcome": {"outcome": "cancelled"}}
            )
            outcome = AcpPermissionOutcome.CANCELLED
        if self.permission_observer is not None:
            await self._observe_permission(
                AcpPermissionDecision(
                    policy=self.permission_policy,
                    outcome=outcome,
                    option_kind=selected_kind,
                    observer_context=self.observer_context,
                )
            )
        return response

    async def _observe_permission(self, event: "AcpPermissionDecision") -> None:
        if self.permission_observer is None:
            return
        try:
            await self.permission_observer(event)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
        except Exception:
            # Observability must never alter the policy response or expose callback details.
            return


class AcpStderrMode(str, Enum):
    """How an ACP agent process exposes standard error."""

    INHERIT = "inherit"
    PIPE = "pipe"
    DEVNULL = "devnull"


class AcpPermissionPolicy(str, Enum):
    """Permission response policy for ACP agent-native requests."""

    DENY = "deny"
    ALLOW_ONCE = "allow_once"


class AcpPermissionOutcome(str, Enum):
    """Outcome applied to one ACP permission request."""

    CANCELLED = "cancelled"
    SELECTED = "selected"


@dataclass(frozen=True, slots=True)
class AcpPermissionDecision:
    """Redacted observation of an applied ACP permission policy decision."""

    policy: AcpPermissionPolicy
    outcome: AcpPermissionOutcome
    option_kind: str | None = None
    observer_context: str | None = None


AcpPermissionObserver = Callable[[AcpPermissionDecision], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class AcpSessionUpdate:
    """JSON-safe snapshot of one ACP session/update notification."""

    session_id: str
    update: Mapping[str, object]


AcpSessionUpdateObserver = Callable[[AcpSessionUpdate], Awaitable[None]]


class AcpDiscoverySource(str, Enum):
    """Source used for one ACP discovery selector."""

    CONFIG_OPTION = "config_option"
    LEGACY_MODE = "legacy_mode"
    LEGACY_MODEL = "legacy_model"
    ROUTER_MODEL = "router_model"
    UNREPORTED = "unreported"


class AcpCapabilityAvailability(str, Enum):
    """Whether an ACP discovery category was reported and had a selector."""

    AVAILABLE = "available"
    UNSUPPORTED = "unsupported"
    UNREPORTED = "unreported"


class AcpErrorCode(str, Enum):
    """Stable machine-readable ACP failure categories."""

    AUTHENTICATION_REQUIRED = "authentication_required"
    TIMEOUT = "timeout"
    TRANSPORT_CLOSED = "transport_closed"
    INVALID_RESPONSE = "invalid_response"
    AGENT_REJECTED = "agent_rejected"
    MODEL_UNAVAILABLE = "model_unavailable"
    MODE_UNAVAILABLE = "mode_unavailable"
    EFFORT_UNAVAILABLE = "effort_unavailable"
    SELECTION_UNCONFIRMED = "selection_unconfirmed"
    CONFIGURATION_CONFLICT = "configuration_conflict"
    UNSUPPORTED_FEATURE = "unsupported_feature"
    REFUSAL = "refusal"


class AcpWorkerDisposition(str, Enum):
    """Whether an ACP worker may be reused after an operation failure."""

    REUSABLE = "reusable"
    CLOSED = "closed"


class AcpProviderError(ProviderError):
    """ACP provider failure with a stable code and worker disposition."""

    def __init__(
        self,
        message: str,
        *,
        code: AcpErrorCode,
        worker_disposition: AcpWorkerDisposition,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.worker_disposition = worker_disposition


class AcpAuthenticationError(AuthenticationError):
    """ACP authentication failure with a stable machine-readable code."""

    code = AcpErrorCode.AUTHENTICATION_REQUIRED
    worker_disposition = AcpWorkerDisposition.CLOSED


class AcpUnsupportedFeatureError(UnsupportedFeatureError):
    """ACP feature or selector is unavailable under a stable code."""

    def __init__(self, message: str, *, code: AcpErrorCode) -> None:
        super().__init__(message)
        self.code = code
        self.worker_disposition = AcpWorkerDisposition.REUSABLE


class AcpConfigurationError(ConfigurationError):
    """ACP request configuration conflict with a stable machine-readable code."""

    def __init__(self, message: str, *, code: AcpErrorCode) -> None:
        super().__init__(message)
        self.code = code
        self.worker_disposition = AcpWorkerDisposition.REUSABLE


@dataclass(frozen=True, slots=True)
class AcpOption:
    """One model, mode, or effort value advertised by an ACP agent."""

    value: str
    display_name: str
    description: str | None = None
    group_id: str | None = None
    group_name: str | None = None


@dataclass(frozen=True, slots=True)
class AcpSelector:
    """Detailed provider-neutral metadata for one ACP discovery category."""

    category: str
    source: AcpDiscoverySource
    config_id: str | None
    description: str | None
    options: tuple[AcpOption, ...]
    current_value: str | None
    current_value_reported: bool
    availability: AcpCapabilityAvailability


@dataclass(frozen=True, slots=True)
class AcpDiscovery:
    """Options advertised by one newly created ACP session."""

    models: tuple[AcpOption, ...] | None
    modes: tuple[AcpOption, ...] | None
    efforts: tuple[AcpOption, ...] | None
    selectors: tuple[AcpSelector, ...] = ()


async def _discard_stderr(stream: asyncio.StreamReader) -> None:
    """Drain child stderr without retaining or forwarding its contents."""
    while await stream.read(64 * 1024):
        pass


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
        permission_observer: AcpPermissionObserver | None = None,
        permission_observer_context: str | None = None,
        timeout_seconds: float = 300.0,
        json_schema_max_retries: int = 2,
        stderr_mode: AcpStderrMode = AcpStderrMode.DEVNULL,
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
        if not isinstance(stderr_mode, AcpStderrMode):
            raise ConfigurationError("stderr_mode must be an AcpStderrMode value.")
        if not isinstance(permission_policy, AcpPermissionPolicy):
            raise ConfigurationError("permission_policy must be an AcpPermissionPolicy value.")
        if permission_observer is not None and not callable(permission_observer):
            raise ConfigurationError("permission_observer must be an async callable or None.")
        if permission_observer_context is not None and not isinstance(permission_observer_context, str):
            raise ConfigurationError("permission_observer_context must be a string or None.")

        self._command = tuple(command)
        self._cwd = workspace
        self._env = dict(env or {})
        self._mode = mode
        self._effort = effort
        self._router_model = router_model
        self._stderr_mode = stderr_mode
        self._permission_policy = permission_policy
        self._permission_observer = permission_observer
        self._permission_observer_context = permission_observer_context
        self._timeout_seconds = timeout_seconds
        self._json_schema_max_retries = json_schema_max_retries
        self._closed = False
        self._workers: set["AcpWorker"] = set()

    def __repr__(self) -> str:
        return f"AcpClient(command={self._command[0]!r}, cwd={str(self._cwd)!r})"

    def _new_callbacks(self) -> _ClientCallbacks:
        return _ClientCallbacks(
            self._permission_policy,
            self._permission_observer,
            observer_context=self._permission_observer_context,
        )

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
                    callbacks = self._new_callbacks()
                    connection = acp.connect_to_agent(
                        callbacks, writer, reader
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
                        session = await _apply_configured_discovery_mode(
                            self, connection, callbacks, session
                        )
                        return _discovery_from_session(self, session)
                    finally:
                        await connection.close()
        except TimeoutError as error:
            raise _acp_provider_error(
                "The ACP discovery request timed out.", AcpErrorCode.TIMEOUT
            ) from error
        except acp.RequestError as error:
            if error.code == acp.RequestError.auth_required().code:
                raise AcpAuthenticationError("The ACP agent requires authentication.") from None
            raise _acp_provider_error(
                "The ACP agent rejected the discovery request.", AcpErrorCode.AGENT_REJECTED
            ) from None
        except (OSError, EOFError) as error:
            raise _acp_provider_error(
                "Could not communicate with the ACP agent.", AcpErrorCode.TRANSPORT_CLOSED
            ) from error
        except ConfigurationError:
            raise
        except (RuntimeError, ValueError):
            raise _acp_provider_error(
                "The ACP agent returned an invalid discovery response.", AcpErrorCode.INVALID_RESPONSE
            ) from None

    async def list_models(self) -> tuple[AcpOption, ...]:
        """List selectable models advertised by the ACP agent."""
        options = (await self.discover()).models
        if options is None:
            raise AcpUnsupportedFeatureError(
                "The ACP agent does not advertise selectable models.",
                code=AcpErrorCode.MODEL_UNAVAILABLE,
            )
        return options

    async def list_modes(self) -> tuple[AcpOption, ...]:
        """List selectable modes advertised by the ACP agent."""
        options = (await self.discover()).modes
        if options is None:
            raise AcpUnsupportedFeatureError(
                "The ACP agent does not advertise session modes.", code=AcpErrorCode.MODE_UNAVAILABLE
            )
        return options

    async def list_efforts(self) -> tuple[AcpOption, ...]:
        """List thought-level choices advertised by the ACP agent."""
        options = (await self.discover()).efforts
        if options is None:
            raise AcpUnsupportedFeatureError(
                "The ACP agent does not advertise effort options.",
                code=AcpErrorCode.EFFORT_UNAVAILABLE,
            )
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
            raise _acp_provider_error("The ACP request timed out.", AcpErrorCode.TIMEOUT) from error
        except acp.RequestError as error:
            if error.code == acp.RequestError.auth_required().code:
                raise AcpAuthenticationError("The ACP agent requires authentication.") from None
            raise _acp_provider_error(
                "The ACP agent rejected the request.", AcpErrorCode.AGENT_REJECTED
            ) from None
        except AcpProviderError:
            raise
        except StructuredOutputValidationError:
            raise
        except ProviderError:
            raise _acp_provider_error(
                "The ACP agent returned an invalid response.", AcpErrorCode.INVALID_RESPONSE
            ) from None
        except (OSError, EOFError) as error:
            raise _acp_provider_error(
                "Could not communicate with the ACP agent.", AcpErrorCode.TRANSPORT_CLOSED
            ) from error
        except ConfigurationError:
            raise
        except (RuntimeError, ValueError):
            raise _acp_provider_error(
                "The ACP agent returned an invalid response.", AcpErrorCode.INVALID_RESPONSE
            ) from None

    async def stream(
        self,
        request: GenerationRequest,
    ) -> AsyncGenerator[GenerationCompleted | TextDelta, None]:
        """Yield ACP text updates and a completion event for unconstrained requests."""
        self._ensure_open()
        self._ensure_request_supported(request)
        if request.json_schema is not None:
            raise AcpUnsupportedFeatureError(
                "JSON Schema-constrained ACP requests are not supported in streaming mode.",
                code=AcpErrorCode.UNSUPPORTED_FEATURE,
            )
        if request.tools or any(
            message.role == "tool" or message.tool_calls for message in request.messages
        ):
            raise AcpUnsupportedFeatureError(
                "ACP application tool calls are not supported in streaming mode.",
                code=AcpErrorCode.UNSUPPORTED_FEATURE,
            )
        try:
            async with asyncio.timeout(self._timeout_seconds):
                async with self._agent_transport() as (reader, writer):
                    callbacks = self._new_callbacks()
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
            raise _acp_provider_error("The ACP stream timed out.", AcpErrorCode.TIMEOUT) from error
        except acp.RequestError as error:
            if error.code == acp.RequestError.auth_required().code:
                raise AcpAuthenticationError("The ACP agent requires authentication.") from None
            raise _acp_provider_error(
                "The ACP agent rejected the request.", AcpErrorCode.AGENT_REJECTED
            ) from None
        except AcpProviderError:
            raise
        except StructuredOutputValidationError:
            raise
        except ProviderError:
            raise _acp_provider_error(
                "The ACP agent returned an invalid stream response.", AcpErrorCode.INVALID_RESPONSE
            ) from None
        except (OSError, EOFError) as error:
            raise _acp_provider_error(
                "Could not communicate with the ACP agent.", AcpErrorCode.TRANSPORT_CLOSED
            ) from error
        except ConfigurationError:
            raise
        except (RuntimeError, ValueError):
            raise _acp_provider_error(
                "The ACP agent returned an invalid stream response.", AcpErrorCode.INVALID_RESPONSE
            ) from None

    async def _generate_request(self, request: GenerationRequest) -> GenerationResponse:
        async with self._agent_transport() as (reader, writer):
            callbacks = self._new_callbacks()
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
        stderr_drain: asyncio.Task[None] | None = None
        stderr = {
            AcpStderrMode.INHERIT: None,
            AcpStderrMode.PIPE: asyncio.subprocess.PIPE,
            AcpStderrMode.DEVNULL: asyncio.subprocess.DEVNULL,
        }[self._stderr_mode]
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
                stderr=stderr,
                shutdown_timeout=0.1 if job is not None else 2.0,
            ) as (reader, writer, process):
                if self._stderr_mode is AcpStderrMode.PIPE and process.stderr is not None:
                    stderr_drain = asyncio.create_task(_discard_stderr(process.stderr))
                try:
                    if job is not None:
                        ready = await asyncio.wait_for(reader.readline(), timeout=30.0)
                        if ready != b"UNIFIED_AI_CLIENT_WINDOWS_JOB_READY\n":
                            raise _acp_provider_error(
                                "Could not initialize Windows ACP process cleanup.",
                                AcpErrorCode.INVALID_RESPONSE,
                            )
                    yield reader, writer
                finally:
                    reader_drain = asyncio.create_task(reader.read())
        finally:
            try:
                if reader_drain is not None:
                    with suppress(Exception):
                        await reader_drain
                if stderr_drain is not None:
                    with suppress(Exception):
                        await stderr_drain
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
                    raise AcpUnsupportedFeatureError(
                        "The requested ACP mode is unavailable.", code=AcpErrorCode.MODE_UNAVAILABLE
                    )
                if self._mode != state.current_mode_id:
                    await connection.set_session_mode(self._mode, session.session_id)
                    await asyncio.sleep(0)
                    if callbacks.mode_updates.get(session.session_id) != self._mode:
                        raise _acp_provider_error(
                            "The ACP agent did not confirm the requested mode.",
                            AcpErrorCode.SELECTION_UNCONFIRMED,
                            AcpWorkerDisposition.CLOSED,
                        )
                    config_options = callbacks.config_updates.get(session.session_id, config_options)

        model_selector = _find_config_selector(config_options, "model")
        model_state = session.models
        has_model_selector = model_selector is not None or model_state is not None
        if self._router_model is not None:
            if has_model_selector:
                raise AcpConfigurationError(
                    "router_model conflicts with an advertised model selector.",
                    code=AcpErrorCode.CONFIGURATION_CONFLICT,
                )
            if request.model != self._router_model:
                raise AcpUnsupportedFeatureError(
                    "The requested model does not match router_model.",
                    code=AcpErrorCode.MODEL_UNAVAILABLE,
                )
        elif model_selector is not None:
            config_options = await _set_config_option(
                connection, session.session_id, config_options, "model", request.model
            )
        elif model_state is not None:
            await self._select_model(connection, session, request.model)
        else:
            raise AcpUnsupportedFeatureError(
                "The ACP agent does not advertise selectable models.",
                code=AcpErrorCode.MODEL_UNAVAILABLE,
            )

        effort = request.effort if request.effort is not None else self._effort
        if effort is not None:
            if _find_config_selector(config_options, "thought_level") is None:
                raise AcpUnsupportedFeatureError(
                    "The ACP agent does not advertise effort options.",
                    code=AcpErrorCode.EFFORT_UNAVAILABLE,
                )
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
            raise AcpUnsupportedFeatureError(
                "The ACP agent does not advertise selectable models.",
                code=AcpErrorCode.MODEL_UNAVAILABLE,
            )
        current_model = model_state.current_model_id
        available_ids = {available_model.model_id for available_model in model_state.available_models}
        if model == current_model:
            return
        if model not in available_ids:
            raise AcpUnsupportedFeatureError(
                "The requested model is unavailable from the ACP agent.",
                code=AcpErrorCode.MODEL_UNAVAILABLE,
            )
        await connection.set_session_model(session.session_id, model)

    def _ensure_open(self) -> None:
        if self._closed:
            raise ConfigurationError("The ACP client is closed.")

    @staticmethod
    def _ensure_request_supported(request: GenerationRequest) -> None:
        if request.temperature is not None or request.max_tokens is not None or request.stop is not None:
            raise AcpUnsupportedFeatureError(
                "The ACP adapter does not support OpenAI-compatible request controls.",
                code=AcpErrorCode.UNSUPPORTED_FEATURE,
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
            callbacks = self._client._new_callbacks()
            connection = acp.connect_to_agent(callbacks, writer, reader)
            callbacks.raw_event_forwarding = _observe_raw_session_updates(connection, callbacks)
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
                raise AcpAuthenticationError("The ACP agent requires authentication.") from None
            raise _acp_provider_error(
                "The ACP agent rejected worker initialization.",
                AcpErrorCode.AGENT_REJECTED,
                AcpWorkerDisposition.CLOSED,
            ) from None
        except (OSError, EOFError) as error:
            self._closed = True
            self._client._workers.discard(self)
            await self._close_transport()
            raise _acp_provider_error(
                "Could not initialize the ACP worker.",
                AcpErrorCode.TRANSPORT_CLOSED,
                AcpWorkerDisposition.CLOSED,
            ) from error
        except (RuntimeError, ValueError) as error:
            self._closed = True
            self._client._workers.discard(self)
            await self._close_transport()
            raise _acp_provider_error(
                "The ACP agent returned an invalid initialization response.",
                AcpErrorCode.INVALID_RESPONSE,
                AcpWorkerDisposition.CLOSED,
            ) from error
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
                    callbacks = self._require_callbacks()
                    session = await _owned_new_session(connection, self._client._cwd)
                    session = await _apply_configured_discovery_mode(
                        self._client, connection, callbacks, session
                    )
                    return _discovery_from_session(self._client, session)
            except TimeoutError as error:
                await self._mark_unusable()
                raise _acp_provider_error(
                    "The ACP worker discovery request timed out and the worker was closed.",
                    AcpErrorCode.TIMEOUT,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except acp.RequestError as error:
                await self._mark_unusable()
                if error.code == acp.RequestError.auth_required().code:
                    raise AcpAuthenticationError("The ACP agent requires authentication.") from None
                raise _acp_provider_error(
                    "The ACP agent rejected the worker discovery request.",
                    AcpErrorCode.AGENT_REJECTED,
                    AcpWorkerDisposition.CLOSED,
                ) from None
            except (OSError, EOFError) as error:
                await self._mark_unusable()
                raise _acp_provider_error(
                    "Could not communicate with the ACP worker.",
                    AcpErrorCode.TRANSPORT_CLOSED,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except ConfigurationError:
                raise
            except (RuntimeError, ValueError) as error:
                await self._mark_unusable()
                raise _acp_provider_error(
                    "The ACP worker received an invalid response.",
                    AcpErrorCode.INVALID_RESPONSE,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except asyncio.CancelledError:
                await self._mark_unusable()
                raise

    async def generate(
        self,
        request: GenerationRequest,
        *,
        session_update_observer: AcpSessionUpdateObserver | None = None,
        observer_context: str | None = None,
    ) -> GenerationResponse:
        """Run one isolated generation session and optionally observe its session updates."""
        self._ensure_open()
        self._client._ensure_request_supported(request)
        if session_update_observer is not None and not callable(session_update_observer):
            raise ConfigurationError("session_update_observer must be an async callable or None.")
        if observer_context is not None and not isinstance(observer_context, str):
            raise ConfigurationError("observer_context must be a string or None.")
        async with self._operation_lock():
            callbacks = self._require_callbacks()
            previous_context = callbacks.observer_context
            previous_observer = callbacks.session_update_observer
            previous_operation_task = callbacks.operation_task
            callbacks.observer_context = (
                observer_context
                if observer_context is not None
                else self._client._permission_observer_context
            )
            callbacks.session_update_observer = session_update_observer
            callbacks.operation_task = asyncio.current_task()
            callbacks.update_error = None
            try:
                async with asyncio.timeout(self._client._timeout_seconds):
                    return await self._generate_session(request, callbacks)
            except TimeoutError as error:
                await self._mark_unusable()
                raise _acp_provider_error(
                    "The ACP worker request timed out and the worker was closed.",
                    AcpErrorCode.TIMEOUT,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except acp.RequestError as error:
                await self._mark_unusable()
                if error.code == acp.RequestError.auth_required().code:
                    raise AcpAuthenticationError("The ACP agent requires authentication.") from None
                raise _acp_provider_error(
                    "The ACP agent rejected the worker request.",
                    AcpErrorCode.AGENT_REJECTED,
                    AcpWorkerDisposition.CLOSED,
                ) from None
            except (OSError, EOFError) as error:
                await self._mark_unusable()
                raise _acp_provider_error(
                    "Could not communicate with the ACP worker.",
                    AcpErrorCode.TRANSPORT_CLOSED,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except ConfigurationError:
                raise
            except (RuntimeError, ValueError) as error:
                await self._mark_unusable()
                raise _acp_provider_error(
                    "The ACP worker received an invalid response.",
                    AcpErrorCode.INVALID_RESPONSE,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except AcpProviderError:
                await self._mark_unusable()
                raise
            except AuthenticationError:
                await self._mark_unusable()
                raise
            except StructuredOutputValidationError:
                await self._mark_unusable()
                raise
            except ProviderError as error:
                await self._mark_unusable()
                raise _acp_provider_error(
                    "The ACP agent returned an invalid response.",
                    AcpErrorCode.INVALID_RESPONSE,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except asyncio.CancelledError:
                await self._mark_unusable()
                raise
            finally:
                callbacks.observer_context = previous_context
                callbacks.session_update_observer = previous_observer
                callbacks.operation_task = previous_operation_task

    async def stream(
        self,
        request: GenerationRequest,
        *,
        observer_context: str | None = None,
    ) -> AsyncGenerator[AcpSessionUpdate | GenerationCompleted | TextDelta, None]:
        """Stream one isolated operation; an interrupted turn closes the worker."""
        self._ensure_open()
        if observer_context is not None and not isinstance(observer_context, str):
            raise ConfigurationError("observer_context must be a string or None.")
        self._client._ensure_request_supported(request)
        if request.json_schema is not None:
            raise AcpUnsupportedFeatureError(
                "JSON Schema-constrained ACP requests are not supported in streaming mode.",
                code=AcpErrorCode.UNSUPPORTED_FEATURE,
            )
        if request.tools or any(
            message.role == "tool" or message.tool_calls for message in request.messages
        ):
            raise AcpUnsupportedFeatureError(
                "ACP application tool calls are not supported in streaming mode.",
                code=AcpErrorCode.UNSUPPORTED_FEATURE,
            )
        async with self._operation_lock():
            connection = self._require_connection()
            callbacks = self._require_callbacks()
            prompt_task: asyncio.Task[acp.PromptResponse] | None = None
            queue_task: asyncio.Task[AcpSessionUpdate | TextDelta] | None = None
            completed = False
            reusable_validation_failure = False
            previous_context = callbacks.observer_context
            previous_event_queue = callbacks.event_queue
            previous_operation_task = callbacks.operation_task
            callbacks.observer_context = (
                observer_context
                if observer_context is not None
                else self._client._permission_observer_context
            )
            callbacks.operation_task = asyncio.current_task()
            callbacks.update_error = None
            try:
                async with asyncio.timeout(self._client._timeout_seconds):
                    event_queue: asyncio.Queue[AcpSessionUpdate | TextDelta] = asyncio.Queue(
                        maxsize=64
                    )
                    callbacks.event_queue = event_queue
                    session = await _owned_new_session(connection, self._client._cwd)
                    await self._client._apply_session_options(connection, callbacks, session, request)
                    callbacks.text_parts.clear()
                    callbacks.text_queue = None
                    prompt_task = asyncio.create_task(
                        connection.prompt(
                            [acp.text_block(_initial_prompt(request))],
                            session_id=session.session_id,
                        )
                    )
                    queue_task = asyncio.create_task(event_queue.get())
                    while True:
                        done, _pending = await asyncio.wait(
                            {prompt_task, queue_task}, return_when=asyncio.FIRST_COMPLETED
                        )
                        if queue_task in done:
                            yield queue_task.result()
                            queue_task = asyncio.create_task(event_queue.get())
                        if prompt_task in done:
                            await asyncio.sleep(0)
                            while True:
                                if queue_task.done():
                                    yield queue_task.result()
                                    queue_task = asyncio.create_task(event_queue.get())
                                while not event_queue.empty():
                                    yield event_queue.get_nowait()
                                if callbacks.pending_updates == 0:
                                    if queue_task.done():
                                        continue
                                    break
                                await callbacks.updates_idle.wait()
                            await callbacks.wait_for_updates()
                            result = await prompt_task
                            reason = getattr(result.stop_reason, "value", result.stop_reason)
                            yield GenerationCompleted(str(reason))
                            completed = True
                            break
            except TimeoutError as error:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise _acp_provider_error(
                    "The ACP worker stream timed out and the worker was closed.",
                    AcpErrorCode.TIMEOUT,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except acp.RequestError as error:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                if error.code == acp.RequestError.auth_required().code:
                    raise AcpAuthenticationError("The ACP agent requires authentication.") from None
                raise _acp_provider_error(
                    "The ACP agent rejected the worker stream request.",
                    AcpErrorCode.AGENT_REJECTED,
                    AcpWorkerDisposition.CLOSED,
                ) from None
            except (AcpUnsupportedFeatureError, AcpConfigurationError):
                reusable_validation_failure = True
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise
            except (OSError, EOFError) as error:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise _acp_provider_error(
                    "Could not communicate with the ACP worker.",
                    AcpErrorCode.TRANSPORT_CLOSED,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except (RuntimeError, ValueError) as error:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise _acp_provider_error(
                    "The ACP worker received an invalid stream response.",
                    AcpErrorCode.INVALID_RESPONSE,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except AcpProviderError:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise
            except StructuredOutputValidationError:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise
            except ProviderError as error:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise _acp_provider_error(
                    "The ACP agent returned an invalid stream response.",
                    AcpErrorCode.INVALID_RESPONSE,
                    AcpWorkerDisposition.CLOSED,
                ) from error
            except asyncio.CancelledError:
                await _cancel_and_consume_tasks(queue_task, prompt_task)
                raise
            finally:
                async def cleanup_stream() -> None:
                    callbacks.text_queue = None
                    callbacks.event_queue = previous_event_queue
                    await _cancel_and_consume_tasks(queue_task, prompt_task)
                    try:
                        await callbacks.wait_for_updates()
                    except ValueError:
                        pass
                    callbacks.observer_context = previous_context
                    callbacks.operation_task = previous_operation_task
                    if not completed and not reusable_validation_failure:
                        await self._mark_unusable()

                await _finish_cleanup(cleanup_stream())

    async def _generate_session(
        self,
        request: GenerationRequest,
        callbacks: _ClientCallbacks,
    ) -> GenerationResponse:
        connection = self._require_connection()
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
            await callbacks.wait_for_updates()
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



async def _apply_configured_discovery_mode(
    client: AcpClient,
    connection: acp.Agent,
    callbacks: _ClientCallbacks,
    session: acp.NewSessionResponse,
) -> acp.NewSessionResponse:
    """Apply the client's configured mode before reporting mode-dependent selectors."""
    mode = client._mode
    if mode is None:
        return session

    config_options = session.config_options
    mode_selector = _find_config_selector(config_options, "mode")
    if mode_selector is not None:
        updated_options = await _set_config_option(
            connection, session.session_id, config_options, "mode", mode
        )
        return session.model_copy(update={"config_options": updated_options})

    mode_state = session.modes
    if mode_state is None or mode not in {item.id for item in mode_state.available_modes}:
        raise AcpUnsupportedFeatureError(
            "The requested ACP mode is unavailable.", code=AcpErrorCode.MODE_UNAVAILABLE
        )
    if mode == mode_state.current_mode_id:
        return session

    await connection.set_session_mode(mode, session.session_id)
    await asyncio.sleep(0)
    if callbacks.mode_updates.get(session.session_id) != mode:
        raise _acp_provider_error(
            "The ACP agent did not confirm the requested mode.",
            AcpErrorCode.SELECTION_UNCONFIRMED,
            AcpWorkerDisposition.CLOSED,
        )
    updated_options = callbacks.config_updates.get(session.session_id, config_options)
    updated_modes = mode_state.model_copy(update={"current_mode_id": mode})
    return session.model_copy(update={"modes": updated_modes, "config_options": updated_options})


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
            raise AcpConfigurationError(
                "router_model conflicts with an advertised ACP model selector.",
                code=AcpErrorCode.CONFIGURATION_CONFLICT,
            )
        models = (AcpOption(client._router_model, "Configured router model"),)
    modes = None
    if session.modes is not None:
        modes = tuple(AcpOption(item.id, item.name) for item in session.modes.available_modes)
    efforts = _config_options(session.config_options, "thought_level")
    config_modes = _config_options(session.config_options, "mode")
    if config_modes is not None:
        modes = config_modes
    selectors: list[AcpSelector] = []
    seen_categories: set[str] = set()
    config_categories = {"model", "mode", "thought_level"}
    config_options = session.config_options
    for category in ("model", "mode", "thought_level"):
        config_selector = _find_config_selector(config_options, category)
        legacy_selector: object | None = None
        legacy_source = AcpDiscoverySource.UNREPORTED
        legacy_current: str | None = None
        if category == "model" and session.models is not None:
            legacy_selector = session.models
            legacy_source = AcpDiscoverySource.LEGACY_MODEL
            current = getattr(session.models, "current_model_id", None)
            legacy_current = current if isinstance(current, str) else None
        elif category == "mode" and session.modes is not None:
            legacy_selector = session.modes
            legacy_source = AcpDiscoverySource.LEGACY_MODE
            current = getattr(session.modes, "current_mode_id", None)
            legacy_current = current if isinstance(current, str) else None

        if config_selector is not None:
            options = _config_selector_options(config_selector)
            current = getattr(config_selector, "current_value", None)
            current_reported = _field_was_reported(config_selector, "current_value")
            selectors.append(
                AcpSelector(
                    category=category,
                    source=AcpDiscoverySource.CONFIG_OPTION,
                    config_id=_optional_string(getattr(config_selector, "id", None)),
                    description=_optional_string(getattr(config_selector, "description", None)),
                    options=options,
                    current_value=current if isinstance(current, str) else None,
                    current_value_reported=current_reported,
                    availability=AcpCapabilityAvailability.AVAILABLE,
                )
            )
        elif legacy_selector is not None:
            if category == "model":
                options = tuple(
                    _option_from_wire(item.model_id, item.name, getattr(item, "description", None))
                    for item in legacy_selector.available_models
                )
            elif category == "mode":
                options = tuple(
                    _option_from_wire(item.id, item.name, getattr(item, "description", None))
                    for item in legacy_selector.available_modes
                )
            else:
                options = ()
            selectors.append(
                AcpSelector(
                    category=category,
                    source=legacy_source,
                    config_id=None,
                    description=_optional_string(getattr(legacy_selector, "description", None)),
                    options=options,
                    current_value=legacy_current,
                    current_value_reported=(
                        _field_was_reported(legacy_selector, "current_model_id")
                        if category == "model"
                        else _field_was_reported(legacy_selector, "current_mode_id")
                    ),
                    availability=AcpCapabilityAvailability.AVAILABLE,
                )
            )
        elif category == "model" and client._router_model is not None:
            selectors.append(
                AcpSelector(
                    category=category,
                    source=AcpDiscoverySource.ROUTER_MODEL,
                    config_id=None,
                    description=None,
                    options=(AcpOption(client._router_model, "Configured router model"),),
                    current_value=client._router_model,
                    current_value_reported=True,
                    availability=AcpCapabilityAvailability.AVAILABLE,
                )
            )
        else:
            selectors.append(
                AcpSelector(
                    category=category,
                    source=AcpDiscoverySource.UNREPORTED,
                    config_id=None,
                    description=None,
                    options=(),
                    current_value=None,
                    current_value_reported=False,
                    availability=AcpCapabilityAvailability.UNREPORTED,
                )
            )
        seen_categories.add(category)

    if isinstance(config_options, list):
        for item in config_options:
            selector = getattr(item, "root", item)
            category = getattr(selector, "category", None)
            if not isinstance(category, str) or category in seen_categories or category in config_categories:
                continue
            current = getattr(selector, "current_value", None)
            selectors.append(
                AcpSelector(
                    category=category,
                    source=AcpDiscoverySource.CONFIG_OPTION,
                    config_id=_optional_string(getattr(selector, "id", None)),
                    description=_optional_string(getattr(selector, "description", None)),
                    options=_config_selector_options(selector),
                    current_value=current if isinstance(current, str) else None,
                    current_value_reported=_field_was_reported(selector, "current_value"),
                    availability=AcpCapabilityAvailability.AVAILABLE,
                )
            )
            seen_categories.add(category)
    return AcpDiscovery(models, modes, efforts, tuple(selectors))


def _session_update_json(update: object) -> Mapping[str, object]:
    if hasattr(update, "model_dump"):
        payload = update.model_dump(  # type: ignore[attr-defined]
            mode="json", by_alias=True, exclude_unset=True
        )
    elif isinstance(update, Mapping):
        payload = dict(update)
    else:
        raise ValueError("Unsupported ACP session update value.")
    if not isinstance(payload, Mapping) or not all(isinstance(key, str) for key in payload):
        raise ValueError("ACP session update must be a JSON object.")
    try:
        snapshot = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("ACP session update is not JSON-safe.") from error
    if not isinstance(snapshot, dict):
        raise ValueError("ACP session update must be a JSON object.")
    return snapshot


def _observe_raw_session_updates(connection: acp.Agent, callbacks: _ClientCallbacks) -> bool:
    raw_connection = getattr(connection, "_conn", None)
    add_observer = getattr(raw_connection, "add_observer", None)
    if not callable(add_observer):
        return False

    async def forward_unknown(event: StreamEvent) -> None:
        if event.direction is not StreamDirection.INCOMING:
            return
        message = event.message
        params = message.get("params")
        if message.get("method") != "session/update" or not isinstance(params, Mapping):
            return
        session_id = params.get("sessionId")
        update = params.get("update")
        if not isinstance(session_id, str) or not isinstance(update, Mapping):
            return
        update_kind = update.get("sessionUpdate")
        if not isinstance(update_kind, str):
            return
        await callbacks.forward_raw_session_update(session_id, update)

    add_observer(forward_unknown)
    return True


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
            raise AcpConfigurationError(
                "ACP tool prompt exceeds the 1 MiB limit.", code=AcpErrorCode.CONFIGURATION_CONFLICT
            )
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
    selector = _find_config_selector(options, category)
    return _config_selector_options(selector) if selector is not None else None


def _config_selector_options(selector: object) -> tuple[AcpOption, ...]:
    result: list[AcpOption] = []
    for choice in getattr(selector, "options", ()):
        is_direct_choice = isinstance(getattr(choice, "value", None), str)
        choices = (choice,) if is_direct_choice else getattr(choice, "options", ())
        group_id = None if is_direct_choice else _optional_string(getattr(choice, "group", None))
        group_name = None if is_direct_choice else _optional_string(getattr(choice, "name", None))
        for value in choices:
            option_value = getattr(value, "value", None)
            display_name = getattr(value, "name", None)
            if isinstance(option_value, str) and isinstance(display_name, str):
                result.append(
                    _option_from_wire(
                        option_value,
                        display_name,
                        getattr(value, "description", None),
                        group_id=group_id,
                        group_name=group_name,
                    )
                )
    return tuple(result)


def _option_from_wire(
    value: str,
    display_name: str,
    description: object,
    *,
    group_id: str | None = None,
    group_name: str | None = None,
) -> AcpOption:
    return AcpOption(
        value,
        display_name,
        description if isinstance(description, str) else None,
        group_id,
        group_name,
    )


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _field_was_reported(model: object, field_name: str) -> bool:
    fields_set = getattr(model, "model_fields_set", None)
    if isinstance(fields_set, set):
        return field_name in fields_set
    return getattr(model, field_name, None) is not None


def _selector_error_code(category: str) -> AcpErrorCode:
    return {
        "model": AcpErrorCode.MODEL_UNAVAILABLE,
        "mode": AcpErrorCode.MODE_UNAVAILABLE,
        "thought_level": AcpErrorCode.EFFORT_UNAVAILABLE,
    }.get(category, AcpErrorCode.UNSUPPORTED_FEATURE)


def _acp_provider_error(
    message: str,
    code: AcpErrorCode,
    worker_disposition: AcpWorkerDisposition = AcpWorkerDisposition.CLOSED,
) -> AcpProviderError:
    return AcpProviderError(message, code=code, worker_disposition=worker_disposition)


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
        raise AcpUnsupportedFeatureError(
            f"The requested ACP {category} is unavailable.", code=_selector_error_code(category)
        )
    if getattr(selector, "current_value", None) == value:
        return list(options) if isinstance(options, list) else []
    config_id = getattr(selector, "id", None)
    if not isinstance(config_id, str) or not config_id:
        raise _acp_provider_error(
            "The ACP agent advertised an invalid configuration option.",
            AcpErrorCode.INVALID_RESPONSE,
            AcpWorkerDisposition.CLOSED,
        )
    try:
        result = await connection.set_config_option(config_id, session_id, value)
    except acp.RequestError as error:
        if error.code == acp.RequestError.auth_required().code:
            raise AcpAuthenticationError("The ACP agent requires authentication.") from None
        raise _acp_provider_error(
            "The ACP agent did not confirm the requested configuration option.",
            AcpErrorCode.SELECTION_UNCONFIRMED,
            AcpWorkerDisposition.CLOSED,
        ) from None
    updated_options = getattr(result, "config_options", None)
    if not isinstance(updated_options, list):
        raise _acp_provider_error(
            "The ACP agent did not return updated configuration options.",
            AcpErrorCode.SELECTION_UNCONFIRMED,
            AcpWorkerDisposition.CLOSED,
        )
    selected = _find_config_selector(updated_options, category)
    if getattr(selected, "current_value", None) != value:
        raise _acp_provider_error(
            f"The ACP agent did not confirm the requested {category}.",
            AcpErrorCode.SELECTION_UNCONFIRMED,
            AcpWorkerDisposition.CLOSED,
        )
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
        raise _acp_provider_error(
            "The ACP agent returned a tool call when tool_choice was 'none'.",
            AcpErrorCode.INVALID_RESPONSE,
        )
    return {"text": "", "finish_reason": "tool_calls", "tool_calls": (tool_call,)}
