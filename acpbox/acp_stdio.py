"""
ACP client over stdio with a configurable pool of long-lived processes per worker.
"""

import asyncio
import ctypes
import json
import logging
import ntpath
import os
import shutil
import sys
import uuid
from collections import deque
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from collections.abc import AsyncGenerator, Awaitable, Callable
from ctypes import wintypes
from typing import Any, Literal, Sequence

import anyio
from acp.exceptions import RequestError
from acp.schema import RequestPermissionResponse, TextContentBlock

TurnStreamEvent = (
    tuple[Literal["text"], str]
    | tuple[Literal["done"], str]
    | tuple[Literal["session"], dict[str, Any]]
)

logger = logging.getLogger(__name__)
diagnostic_request_id: ContextVar[str | None] = ContextVar("diagnostic_request_id", default=None)


class _WindowsJob:
    """Own a Windows job until every process in its tree must be stopped."""

    def __init__(self) -> None:
        class BasicLimit(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                ("flags", wintypes.DWORD), ("minimum_working_set", ctypes.c_size_t),
                ("maximum_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "reads", "writes", "others", "read_bytes", "write_bytes", "other_bytes"
            )]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("basic", BasicLimit), ("io", IoCounters), ("process_memory", ctypes.c_size_t),
                ("job_memory", ctypes.c_size_t), ("peak_process_memory", ctypes.c_size_t),
                ("peak_job_memory", ctypes.c_size_t),
            ]

        self.name = f"acpbox-{uuid.uuid4()}"
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self._kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self._kernel.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
        ]
        self._kernel.SetInformationJobObject.restype = wintypes.BOOL
        self._kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        ctypes.set_last_error(0)
        self._handle = self._kernel.CreateJobObjectW(None, self.name)
        error = ctypes.get_last_error()
        if not self._handle:
            raise ctypes.WinError(error)
        if error == 183:  # ERROR_ALREADY_EXISTS
            self.close()
            raise OSError("ACP process job already exists")
        limits = ExtendedLimit()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self._kernel.SetInformationJobObject(self._handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def close(self) -> None:
        if self._handle:
            self._kernel.CloseHandle(self._handle)
            self._handle = None

# Default asyncio subprocess StreamReader limit is 64 KiB; ACP JSON-RPC lines (e.g. large
# tool lists from opencode) can exceed that. Pass limit= to create_subprocess_exec and use
# readuntil so one line may grow up to _MAX_JSON_LINE bytes.
_MAX_JSON_LINE = 32 * 1024 * 1024


class AcpStdioError(Exception):
    """Raised when ACP stdio handshake or call fails."""

    def __init__(self, message: str, code: str = "server_error") -> None:
        super().__init__(message)
        self.code = code


def _agent_error(error: Any) -> AcpStdioError:
    """Classify only the SDK-defined authentication code; discard agent details."""
    if isinstance(error, dict) and error.get("code") == RequestError.auth_required().code:
        return AcpStdioError(
            "ACP agent authentication required; complete authentication using the agent's provisioning procedure",
            "acp_auth_required",
        )
    return AcpStdioError("ACP agent returned an error", "acp_agent_error")


async def _write_message(stream: asyncio.StreamWriter, obj: dict[str, Any]) -> None:
    """Send one JSON-RPC message (newline-delimited, no embedded newlines)."""
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    stream.write(line.encode("utf-8"))
    await stream.drain()


async def _read_message(stream: asyncio.StreamReader) -> dict[str, Any] | None:
    """Read one newline-delimited JSON-RPC message. Returns None on EOF."""
    try:
        line = await stream.readuntil(b"\n")
    except asyncio.IncompleteReadError as e:
        if not e.partial:
            return None
        line = e.partial
    except asyncio.LimitOverrunError as e:
        raise AcpStdioError(
            f"ACP JSON-RPC line exceeds {_MAX_JSON_LINE} bytes; increase _MAX_JSON_LINE in acp_stdio.py"
        ) from e
    if not line.strip():
        return None
    try:
        message = json.loads(line.decode("utf-8").strip())
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AcpStdioError("Invalid JSON-RPC message from ACP agent", "acp_invalid_message") from exc
    if not isinstance(message, dict):
        raise AcpStdioError("Invalid JSON-RPC message from ACP agent", "acp_invalid_message")
    return message


async def _drain_stderr(
    stream: asyncio.StreamReader,
    *,
    pipe_split: bool = False,
) -> None:
    """Drain and discard untrusted stderr without buffering unbounded lines."""
    try:
        while await stream.read(65536):
            pass
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("ACP stderr drain stopped")


def _subprocess_stderr_arg(mode: str) -> int | None:
    """Map config stderr mode to asyncio subprocess stderr argument."""
    if mode == "inherit":
        return None
    if mode == "devnull":
        return asyncio.subprocess.DEVNULL
    if mode == "pipe":
        return asyncio.subprocess.PIPE
    raise ValueError(f"unknown ACP stderr mode: {mode!r}")


def _resolved_workspace_dir(workspace: str) -> str:
    """Absolute path for ACP session/new cwd."""
    return str(Path(workspace).expanduser().resolve())


def _resolve_command(command: list[str], env: dict[str, str]) -> list[str]:
    """Resolve a bare executable with the subprocess environment's PATH."""
    if not command or os.path.dirname(command[0]) or ntpath.dirname(command[0]):
        return list(command)
    resolved = shutil.which(command[0], path=env.get("PATH"))
    if not resolved:
        return list(command)
    return [resolved, *command[1:]]


def _launch_error(command: Sequence[str]) -> AcpStdioError:
    """Create a sanitized launch error that identifies the configured executable."""
    executable = command[0] if command else "<unspecified>"
    executable_name = ntpath.basename(executable) or executable
    checks = "the configured command and workspace"
    if sys.platform == "win32":
        checks += ", and Windows job restrictions"
    return AcpStdioError(
        f"Unable to launch ACP agent executable {executable_name!r}; check {checks}",
        "acp_launch_error",
    )


async def _spawn_agent(
    command: list[str], env: dict[str, str], workspace: str, stderr: int | None,
) -> tuple[asyncio.subprocess.Process, _WindowsJob | None]:
    """Launch an agent in its own Windows job before it can create descendants."""
    job: _WindowsJob | None = None
    proc: asyncio.subprocess.Process | None = None
    resolved = _resolve_command(command, env)
    try:
        if sys.platform == "win32":
            job = _WindowsJob()
            helper = str(Path(__file__).with_name("_windows_job_child.py"))
            resolved = [sys.executable, helper, job.name, *resolved]
        proc = await asyncio.create_subprocess_exec(
            *resolved, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=stderr, env=env, cwd=workspace, limit=_MAX_JSON_LINE,
        )
        if job is not None:
            assert proc.stdout is not None
            ready = await asyncio.wait_for(proc.stdout.readline(), timeout=30.0)
            if ready != b"ACPBOX_WINDOWS_JOB_READY\n":
                raise _launch_error(command)
        return proc, job
    except BaseException as exc:
        if job is not None:
            job.close()
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            with anyio.CancelScope(shield=True):
                await proc.wait()
        if isinstance(exc, (OSError, asyncio.TimeoutError)):
            raise _launch_error(command) from None
        raise


def _serialize_prompt_blocks(blocks: Sequence[TextContentBlock | dict[str, Any]]) -> list[dict[str, Any]]:
    """Serialize ContentBlock models or plain dicts to JSON-serializable dicts."""
    serialized: list[dict[str, Any]] = []
    for b in blocks:
        if isinstance(b, TextContentBlock):
            serialized.append(b.model_dump(mode="json"))
        else:
            serialized.append(b)
    return serialized


def _parse_capabilities(result: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    """Extract advertised select options and legacy mode state from a new session."""
    capabilities: dict[str, dict[str, Any] | None] = {"mode": None, "model": None, "effort": None}
    categories = {"mode": "mode", "model": "model", "thought_level": "effort"}
    config_options = result.get("configOptions")
    if isinstance(config_options, list):
        for option in config_options:
            if not isinstance(option, dict) or option.get("type") != "select":
                continue
            category = categories.get(option.get("category")) if isinstance(option.get("category"), str) else None
            option_id = option.get("id")
            if not category or capabilities[category] is not None or not isinstance(option_id, str) or not option_id:
                continue
            entries = option.get("options")
            if not isinstance(entries, list):
                continue
            choices: list[dict[str, str]] = []
            seen: set[str] = set()
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                candidates = entry.get("options") if isinstance(entry.get("options"), list) else [entry]
                for candidate in candidates:
                    if not isinstance(candidate, dict):
                        continue
                    value = candidate.get("value")
                    if not isinstance(value, str) or not value or value in seen:
                        continue
                    choice = {"id": value}
                    for key in ("name", "description"):
                        if isinstance(candidate.get(key), str):
                            choice[key] = candidate[key]
                    choices.append(choice)
                    seen.add(value)
            if choices:
                current = option.get("currentValue")
                capabilities[category] = {"source": "config_options", "config_id": option_id,
                                          "current": current if isinstance(current, str) else None,
                                          "options": choices}
    modes = result.get("modes")
    if capabilities["mode"] is None and isinstance(modes, dict):
        available = modes.get("availableModes")
        choices = []
        seen = set()
        if isinstance(available, list):
            for entry in available:
                if not isinstance(entry, dict):
                    continue
                value = entry.get("id")
                if not isinstance(value, str) or not value or value in seen:
                    continue
                choice = {"id": value}
                for key in ("name", "description"):
                    if isinstance(entry.get(key), str):
                        choice[key] = entry[key]
                choices.append(choice)
                seen.add(value)
        if choices:
            current = modes.get("currentModeId")
            capabilities["mode"] = {"source": "legacy_modes", "current": current if isinstance(current, str) else None,
                                    "options": choices}
    return capabilities


async def _request(
    writer: asyncio.StreamWriter,
    reader: asyncio.StreamReader,
    msg_id: int,
    method: str,
    params: dict[str, Any] | None,
    timeout: float = 120.0,
    updates: dict[str, dict[str, Any]] | None = None,
    on_request: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Send JSON-RPC request and wait for response with same id. Raises on error or timeout."""
    req = {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}
    await _write_message(writer, req)
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise AcpStdioError(f"Timeout waiting for response to {method}", "acp_timeout")
        try:
            msg = await asyncio.wait_for(_read_message(reader), timeout=min(remaining, 60.0))
        except asyncio.TimeoutError:
            continue
        if msg is None:
            raise AcpStdioError(f"EOF while waiting for response to {method}", "acp_eof")
        if "method" in msg and "id" in msg:
            if on_request is not None:
                await on_request(msg)
            else:
                await _write_message(writer, {"jsonrpc": "2.0", "id": msg["id"],
                                              "error": {"code": -32601, "message": "Method not found"}})
            continue
        if "id" in msg and msg["id"] == msg_id:
            if "error" in msg:
                raise _agent_error(msg["error"])
            return msg.get("result") or {}
        if updates is not None and msg.get("method") == "session/update":
            notification = msg.get("params")
            if isinstance(notification, dict) and params and notification.get("sessionId") == params.get("sessionId"):
                update = notification.get("update")
                if isinstance(update, dict) and update.get("sessionUpdate") in (
                    "config_option_update", "current_mode_update",
                ):
                    updates[update["sessionUpdate"]] = update


class AcpRunner:
    """
    One ACP agent process, started in lifespan and reused for requests in this worker.
    Use a lock so only one request at a time uses the process (stdio is single-stream).
    """

    def __init__(
        self,
        command: list[str],
        env: dict[str, str],
        workspace: str,
        *,
        stderr_mode: Literal["inherit", "pipe", "devnull"] = "inherit",
        stderr_pipe_split: bool = False,
        permission_policy: Literal["deny", "allow_once"] = "deny",
        mode: str | None = None,
        default_effort: str | None = None,
        router_model: str | None = None,
    ) -> None:
        if permission_policy not in ("deny", "allow_once"):
            raise ValueError("Invalid ACP permission policy")
        self._permission_policy = permission_policy
        self._mode = mode
        self._default_effort = default_effort
        self._router_model = router_model
        self._command = command
        self._env = dict(os.environ) | env
        self._workspace_dir = _resolved_workspace_dir(workspace)
        self._stderr_mode = stderr_mode
        self._stderr_pipe_split = stderr_pipe_split
        self._proc: asyncio.subprocess.Process | None = None
        self._job: _WindowsJob | None = None
        self._stdin_writer: asyncio.StreamWriter | None = None
        self._stdout_reader: asyncio.StreamReader | None = None
        self._next_id = 0
        self._initialized = False
        self._lock = asyncio.Lock()
        self._stderr_drain_task: asyncio.Task[None] | None = None
        self._active_session: str | None = None
        self._needs_restart = False
        self._diagnostic_runner_id = uuid.uuid4().hex
        self._diagnostic_request_id: str | None = None

    async def _recover_interrupted(self) -> None:
        """Cancel the session and discard the process whose stream may be out of sync."""
        with anyio.CancelScope(shield=True):
            if self._active_session and self._stdin_writer:
                try:
                    await asyncio.wait_for(_write_message(self._stdin_writer, {
                        "jsonrpc": "2.0", "method": "session/cancel",
                        "params": {"sessionId": self._active_session},
                    }), timeout=1.0)
                except (OSError, RuntimeError, asyncio.TimeoutError):
                    pass
            self._active_session = None
            await self.stop()
            self._needs_restart = True

    async def _restart_if_needed(self) -> None:
        if self._needs_restart:
            await self.start()
            self._needs_restart = False

    async def _reply_permission(self, msg: dict[str, Any]) -> None:
        """Respond to a permission request without logging tool arguments."""
        perm_id = msg.get("id")
        if perm_id is None or self._stdin_writer is None:
            return
        outcome: dict[str, str] = {"outcome": "cancelled"}
        params = msg.get("params")
        options = params.get("options", []) if isinstance(params, dict) else []
        if self._permission_policy == "allow_once" and isinstance(options, list):
            for option in options:
                if (isinstance(option, dict) and option.get("kind") == "allow_once"
                        and isinstance(option.get("optionId"), str) and option["optionId"]):
                    outcome = {"outcome": "selected", "optionId": option["optionId"]}
                    break
        result = RequestPermissionResponse.model_validate({"outcome": outcome}).model_dump(
            by_alias=True, exclude_none=True
        )
        logger.info("ACP permission decision: policy=%s outcome=%s runner_id=%s request_id=%s",
                    self._permission_policy, outcome["outcome"], self._diagnostic_runner_id,
                    self._diagnostic_request_id or "none")
        await _write_message(self._stdin_writer, {"jsonrpc": "2.0", "id": perm_id, "result": result})

    async def _handle_agent_request(self, msg: dict[str, Any]) -> None:
        """Answer agent requests received while waiting for an ACP response."""
        if msg.get("method") == "session/request_permission":
            await self._reply_permission(msg)
        elif self._stdin_writer is not None:
            await _write_message(self._stdin_writer, {"jsonrpc": "2.0", "id": msg["id"],
                                                     "error": {"code": -32601, "message": "Method not found"}})

    async def start(self) -> None:
        """Spawn the ACP process and run initialize."""
        if self._proc is not None:
            return
        logger.info("Starting ACP agent, stderr=%s", self._stderr_mode)
        stderr_arg = _subprocess_stderr_arg(self._stderr_mode)
        self._proc, self._job = await _spawn_agent(self._command, self._env, self._workspace_dir, stderr_arg)
        assert self._proc.stdin and self._proc.stdout
        self._stdin_writer = self._proc.stdin
        self._stdout_reader = self._proc.stdout
        if self._stderr_mode == "pipe" and self._proc.stderr is not None:
            self._stderr_drain_task = asyncio.create_task(
                _drain_stderr(self._proc.stderr, pipe_split=self._stderr_pipe_split)
            )
        try:
            await self._do_initialize()
        except BaseException:
            await self.stop()
            raise

    async def _do_initialize(self) -> None:
        """Send initialize and set _initialized."""
        if self._initialized or not self._stdin_writer or not self._stdout_reader:
            return
        await _request(
            self._stdin_writer,
            self._stdout_reader,
            self._next_id,
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "acpbox", "version": "0.1.0"},
            },
            timeout=30.0,
            on_request=self._handle_agent_request,
        )
        self._next_id += 1
        self._initialized = True
        logger.debug("ACP agent initialized")

    async def get_agent_models(self) -> list[str]:
        """Return model ids from session/new modes.availableModes. Serialized with _lock."""
        async with self._lock:
            try:
                await self._restart_if_needed()
                return await self._get_agent_models_unsafe()
            except (AcpStdioError, asyncio.CancelledError):
                await self._recover_interrupted()
                raise
            except (BrokenPipeError, ConnectionResetError) as exc:
                await self._recover_interrupted()
                raise AcpStdioError("ACP agent connection closed", "acp_eof") from exc
            finally:
                self._active_session = None

    async def discover_startup_options(self, timeout: float = 30.0) -> tuple[
        dict[str, dict[str, Any] | None], dict[str, dict[str, Any] | None] | None, str
    ]:
        """Discover an initial snapshot and, when possible, the selected mode snapshot."""
        async with self._lock:
            before: dict[str, dict[str, Any] | None] | None = None
            try:
                async with asyncio.timeout(timeout):
                    await self._restart_if_needed()
                    if not self._stdin_writer or not self._stdout_reader:
                        raise AcpStdioError("ACP process not started")
                    await self._do_initialize()
                    state = await _request(self._stdin_writer, self._stdout_reader, self._next_id, "session/new",
                                           {"cwd": self._workspace_dir, "mcpServers": []}, timeout=30.0,
                                           on_request=self._handle_agent_request)
                    self._next_id += 1
                    session_id = state.get("sessionId")
                    if not isinstance(session_id, str) or not session_id:
                        raise AcpStdioError("session/new did not return sessionId")
                    self._active_session = session_id
                    before = _parse_capabilities(state)
                    if self._mode is None:
                        return before, before, "current"
                    mode = before["mode"]
                    if mode is None or self._mode not in [option["id"] for option in mode["options"]]:
                        return before, None, "invalid_mode"
                    selected = await self._select_session_option(session_id, state, "mode", self._mode, 30.0)
                    return before, _parse_capabilities(selected), "applied"
            except TimeoutError as exc:
                await self._recover_interrupted()
                if before is not None:
                    return before, None, "acp_timeout"
                raise AcpStdioError("ACP startup discovery timed out", "acp_timeout") from exc
            except AcpStdioError as exc:
                await self._recover_interrupted()
                if before is not None:
                    return before, None, exc.code
                raise
            except asyncio.CancelledError:
                await self._recover_interrupted()
                raise
            except (BrokenPipeError, ConnectionResetError) as exc:
                await self._recover_interrupted()
                if before is not None:
                    return before, None, "acp_eof"
                raise AcpStdioError("ACP agent connection closed", "acp_eof") from exc
            finally:
                self._active_session = None

    async def get_capabilities(self) -> dict[str, dict[str, Any] | None]:
        """Discover mode, model and effort after applying the configured mode."""
        async with self._lock:
            try:
                await self._restart_if_needed()
                if not self._stdin_writer or not self._stdout_reader:
                    raise AcpStdioError("ACP process not started")
                await self._do_initialize()
                result = await _request(self._stdin_writer, self._stdout_reader, self._next_id, "session/new",
                                        {"cwd": self._workspace_dir, "mcpServers": []}, timeout=30.0,
                                        on_request=self._handle_agent_request)
                self._next_id += 1
                if not isinstance(result.get("sessionId"), str) or not result["sessionId"]:
                    raise AcpStdioError("session/new did not return sessionId")
                self._active_session = result["sessionId"]
                result = await self._select_session_option(self._active_session, result, "mode", self._mode, 30.0)
                return _parse_capabilities(result)
            except (AcpStdioError, asyncio.CancelledError):
                await self._recover_interrupted()
                raise
            except (BrokenPipeError, ConnectionResetError) as exc:
                await self._recover_interrupted()
                raise AcpStdioError("ACP agent connection closed", "acp_eof") from exc
            finally:
                self._active_session = None

    async def _get_agent_models_unsafe(self) -> list[str]:
        if not self._stdin_writer or not self._stdout_reader:
            raise AcpStdioError("ACP process not started")
        await self._do_initialize()
        new_result = await _request(
            self._stdin_writer,
            self._stdout_reader,
            self._next_id,
            "session/new",
            {"cwd": self._workspace_dir, "mcpServers": []},
            timeout=30.0,
            on_request=self._handle_agent_request,
        )
        self._next_id += 1
        session_id = new_result.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise AcpStdioError("session/new did not return sessionId")
        self._active_session = session_id
        if self._router_model is not None and _parse_capabilities(new_result)["model"] is not None:
            raise AcpStdioError("Configured router conflicts with an agent model selector", "acp_router_conflict")
        new_result = await self._select_session_option(session_id, new_result, "mode", self._mode, 30.0)
        models = _parse_capabilities(new_result)["model"]
        if self._router_model is not None:
            if models is not None:
                raise AcpStdioError("Configured router conflicts with an agent model selector", "acp_router_conflict")
            return [self._router_model]
        return [option["id"] for option in models["options"]] if models else []

    async def _select_turn_configuration(
        self, session_id: str, state: dict[str, Any], mode_id: str | None, model_id: str | None,
        effort: str | None, timeout: float,
    ) -> None:
        if self._router_model is not None and _parse_capabilities(state)["model"] is not None:
            raise AcpStdioError("Configured router conflicts with an agent model selector", "acp_router_conflict")
        mode = self._mode if mode_id is None else mode_id
        state = await self._select_session_option(session_id, state, "mode", mode, timeout)
        if model_id is not None:
            models = _parse_capabilities(state)["model"]
            if self._router_model is not None:
                if models is not None:
                    raise AcpStdioError("Configured router conflicts with an agent model selector", "acp_router_conflict")
                if model_id != self._router_model:
                    raise AcpStdioError("Requested model is unavailable", "invalid_model")
            else:
                state = await self._select_session_option(session_id, state, "model", model_id, timeout)
        selected_effort = self._default_effort if effort is None else effort
        try:
            state = await self._select_session_option(session_id, state, "effort", selected_effort, timeout)
        except AcpStdioError as exc:
            if effort is None and self._default_effort is not None and exc.code == "invalid_effort":
                raise AcpStdioError("Configured default effort is unavailable", "acp_invalid_default_effort") from exc
            raise

        final = _parse_capabilities(state)
        if self._router_model is not None and final["model"] is not None:
            raise AcpStdioError("Configured router conflicts with an agent model selector", "acp_router_conflict")
        for category, value in (("mode", mode), ("model", model_id if self._router_model is None else None)):
            capability = final[category]
            if value is not None and (capability is None or capability["current"] != value):
                raise AcpStdioError(f"ACP agent did not confirm final {category} selection", "acp_selection_unconfirmed")

    async def _select_session_option(
        self, session_id: str, state: dict[str, Any], category: str, value: str | None, timeout: float,
    ) -> dict[str, Any]:
        """Set and verify an advertised option, returning the updated session state."""
        if value is None:
            return state
        capability = _parse_capabilities(state)[category]
        if capability is None or value not in [item["id"] for item in capability["options"]]:
            raise AcpStdioError(f"Requested {category} is unavailable", f"invalid_{category}")
        if category == "mode" and capability.get("current") == value:
            return state
        updates: dict[str, dict[str, Any]] = {}
        if capability["source"] == "legacy_modes":
            await _request(self._stdin_writer, self._stdout_reader, self._next_id, "session/set_mode",
                           {"sessionId": session_id, "modeId": value}, timeout=timeout, updates=updates,
                           on_request=self._handle_agent_request)
            self._next_id += 1
            # Legacy mode replies do not confirm whether config options changed.
            current_mode = updates.get("current_mode_update", {}).get("currentModeId", value)
            if current_mode != value:
                raise AcpStdioError("ACP agent did not confirm mode selection", "acp_selection_unconfirmed")
            return {
                **state,
                "modes": {**state["modes"], "currentModeId": current_mode},
                "configOptions": updates.get("config_option_update", {}).get("configOptions"),
            }
        response = await _request(self._stdin_writer, self._stdout_reader, self._next_id,
                                  "session/set_config_option",
                                  {"sessionId": session_id, "configId": capability["config_id"], "value": value},
                                  timeout=timeout, updates=updates, on_request=self._handle_agent_request)
        self._next_id += 1
        # A full setter reply follows the notifications on the wire and supersedes them.
        options = response.get("configOptions", updates.get("config_option_update", {}).get("configOptions"))
        updated = {**state, "configOptions": options}
        if "current_mode_update" in updates and isinstance(state.get("modes"), dict):
            current_mode = updates["current_mode_update"].get("currentModeId")
            updated["modes"] = {**state["modes"], "currentModeId": current_mode}
        selected = _parse_capabilities(updated)[category]
        if selected is None or selected.get("current") != value:
            raise AcpStdioError(f"ACP agent did not confirm {category} selection", "acp_selection_unconfirmed")
        return updated

    async def run_turn(
        self,
        prompt_blocks: Sequence[TextContentBlock | dict[str, Any]],
        mode_id: str | None = None,
        request_timeout: float = 300.0,
        *,
        model_id: str | None = None,
        effort: str | None = None,
    ) -> tuple[str, str, list[dict[str, Any]]]:
        """Run one turn: session/new -> [session/set_mode] -> session/prompt. Serialized with _lock."""
        async with self._lock:
            try:
                await self._restart_if_needed()
                return await self._run_turn_unsafe(prompt_blocks, mode_id, request_timeout, model_id, effort)
            except asyncio.TimeoutError as exc:
                await self._recover_interrupted()
                raise AcpStdioError("ACP request timeout", "acp_timeout") from exc
            except asyncio.CancelledError:
                await self._recover_interrupted()
                raise
            except AcpStdioError:
                await self._recover_interrupted()
                raise
            except (BrokenPipeError, ConnectionResetError) as exc:
                await self._recover_interrupted()
                raise AcpStdioError("ACP agent connection closed", "acp_eof") from exc
            finally:
                self._active_session = None

    async def _run_turn_unsafe(
        self,
        prompt_blocks: Sequence[TextContentBlock | dict[str, Any]],
        mode_id: str | None,
        request_timeout: float,
        model_id: str | None,
        effort: str | None,
    ) -> tuple[str, str, list[dict[str, Any]]]:
        if not self._stdin_writer or not self._stdout_reader:
            raise AcpStdioError("ACP process not started")
        await self._do_initialize()
        prompt_payload = _serialize_prompt_blocks(prompt_blocks)
        new_result = await _request(
            self._stdin_writer,
            self._stdout_reader,
            self._next_id,
            "session/new",
            {"cwd": self._workspace_dir, "mcpServers": []},
            timeout=request_timeout,
            on_request=self._handle_agent_request,
        )
        self._next_id += 1
        session_id = new_result.get("sessionId")
        if not session_id:
            raise AcpStdioError("session/new did not return sessionId")
        self._active_session = session_id
        if model_id is not None or effort is not None or self._mode is not None or self._default_effort is not None:
            await self._select_turn_configuration(session_id, new_result, mode_id, model_id, effort, request_timeout)
        elif mode_id:
            await _request(
                self._stdin_writer,
                self._stdout_reader,
                self._next_id,
                "session/set_mode",
                {"sessionId": session_id, "modeId": mode_id},
                timeout=request_timeout,
                on_request=self._handle_agent_request,
            )
            self._next_id += 1
        prompt_id = self._next_id
        req = {
            "jsonrpc": "2.0",
            "id": prompt_id,
            "method": "session/prompt",
            "params": {"sessionId": session_id, "prompt": prompt_payload},
        }
        await _write_message(self._stdin_writer, req)
        collected_text: list[str] = []
        session_updates: list[dict[str, Any]] = []
        stop_reason = "end_turn"
        while True:
            msg = await asyncio.wait_for(_read_message(self._stdout_reader), timeout=request_timeout)
            if msg is None:
                raise AcpStdioError("EOF before session/prompt response", "acp_eof")
            if "method" in msg and "id" in msg:
                await self._handle_agent_request(msg)
                continue
            if "id" in msg and msg["id"] == prompt_id:
                if "error" in msg:
                    raise _agent_error(msg["error"])
                result = msg.get("result") or {}
                stop_reason = result.get("stopReason", "end_turn")
                break
            if msg.get("method") == "session/update":
                params = msg.get("params") or {}
                update = params.get("update") or {}
                if not isinstance(update, dict):
                    continue
                sut = update.get("sessionUpdate")
                if sut == "agent_message_chunk":
                    content = update.get("content") or {}
                    if isinstance(content, dict) and content.get("type") == "text":
                        collected_text.append(content.get("text") or "")
                    continue
                if sut:
                    session_updates.append(
                        {
                            "sessionId": params.get("sessionId"),
                            "update": update,
                        },
                    )
                continue
            logger.debug("Ignored ACP message")
        self._next_id += 1
        return ("".join(collected_text), stop_reason, session_updates)

    async def run_turn_stream(
        self,
        prompt_blocks: Sequence[TextContentBlock | dict[str, Any]],
        mode_id: str | None = None,
        request_timeout: float = 300.0,
        *,
        model_id: str | None = None,
        effort: str | None = None,
    ) -> AsyncGenerator[TurnStreamEvent, None]:
        """
        Same as run_turn but yield:
        - (\"text\", fragment) per agent_message_chunk (text),
        - (\"session\", {\"sessionId\", \"update\"}) for other session/update kinds (tool_call, tool_call_update, etc.),
        - (\"done\", stop_reason) at end.
        """
        async with self._lock:
            completed = False
            try:
                await self._restart_if_needed()
                async for ev in self._run_turn_stream_unsafe(prompt_blocks, mode_id, request_timeout, model_id, effort):
                    if ev[0] == "done":
                        completed = True
                    yield ev
            except asyncio.TimeoutError as exc:
                raise AcpStdioError("ACP request timeout", "acp_timeout") from exc
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise AcpStdioError("ACP agent connection closed", "acp_eof") from exc
            finally:
                if not completed:
                    await self._recover_interrupted()
                self._active_session = None

    async def _run_turn_stream_unsafe(
        self,
        prompt_blocks: Sequence[TextContentBlock | dict[str, Any]],
        mode_id: str | None,
        request_timeout: float,
        model_id: str | None,
        effort: str | None,
    ) -> AsyncGenerator[TurnStreamEvent, None]:
        if not self._stdin_writer or not self._stdout_reader:
            raise AcpStdioError("ACP process not started")
        await self._do_initialize()
        prompt_payload = _serialize_prompt_blocks(prompt_blocks)
        new_result = await _request(
            self._stdin_writer,
            self._stdout_reader,
            self._next_id,
            "session/new",
            {"cwd": self._workspace_dir, "mcpServers": []},
            timeout=request_timeout,
            on_request=self._handle_agent_request,
        )
        self._next_id += 1
        session_id = new_result.get("sessionId")
        if not session_id:
            raise AcpStdioError("session/new did not return sessionId")
        self._active_session = session_id
        if model_id is not None or effort is not None or self._mode is not None or self._default_effort is not None:
            await self._select_turn_configuration(session_id, new_result, mode_id, model_id, effort, request_timeout)
        elif mode_id:
            await _request(
                self._stdin_writer,
                self._stdout_reader,
                self._next_id,
                "session/set_mode",
                {"sessionId": session_id, "modeId": mode_id},
                timeout=request_timeout,
                on_request=self._handle_agent_request,
            )
            self._next_id += 1
        prompt_id = self._next_id
        req = {
            "jsonrpc": "2.0",
            "id": prompt_id,
            "method": "session/prompt",
            "params": {"sessionId": session_id, "prompt": prompt_payload},
        }
        await _write_message(self._stdin_writer, req)
        stop_reason = "end_turn"
        while True:
            msg = await asyncio.wait_for(_read_message(self._stdout_reader), timeout=request_timeout)
            if msg is None:
                raise AcpStdioError("EOF before session/prompt response", "acp_eof")
            if "method" in msg and "id" in msg:
                await self._handle_agent_request(msg)
                continue
            if "id" in msg and msg["id"] == prompt_id:
                if "error" in msg:
                    raise _agent_error(msg["error"])
                result = msg.get("result") or {}
                stop_reason = result.get("stopReason", "end_turn")
                break
            if msg.get("method") == "session/update":
                params = msg.get("params") or {}
                update = params.get("update") or {}
                if not isinstance(update, dict):
                    continue
                sut = update.get("sessionUpdate")
                if sut == "agent_message_chunk":
                    content = update.get("content") or {}
                    if isinstance(content, dict) and content.get("type") == "text":
                        piece = content.get("text") or ""
                        yield ("text", piece)
                    continue
                if sut:
                    yield (
                        "session",
                        {
                            "sessionId": params.get("sessionId"),
                            "update": update,
                        },
                    )
                continue
            logger.debug("Ignored ACP message")
        self._next_id += 1
        yield ("done", str(stop_reason))

    async def stop(self) -> None:
        """Terminate the ACP process."""
        if self._proc is None:
            return
        p = self._proc
        job = self._job
        stderr_task = self._stderr_drain_task
        self._stderr_drain_task = None
        self._proc = None
        self._job = None
        self._stdin_writer = None
        self._stdout_reader = None
        self._initialized = False
        if job is not None:
            job.close()
        if p.returncode is not None:
            if stderr_task and not stderr_task.done():
                stderr_task.cancel()
                try:
                    await stderr_task
                except asyncio.CancelledError:
                    pass
            return
        logger.info("Stopping ACP agent (PID %s)", p.pid)
        try:
            p.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(p.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
        if stderr_task:
            try:
                await asyncio.wait_for(stderr_task, timeout=3.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                stderr_task.cancel()
                try:
                    await stderr_task
                except asyncio.CancelledError:
                    pass


class AcpRunnerPool:
    """Coordinate independent ACP runners in one worker."""

    def __init__(self, runners: list[AcpRunner]) -> None:
        if not runners:
            raise ValueError("ACP pool must contain at least one runner")
        self._runners = runners
        self._available: deque[AcpRunner] = deque()
        self._condition = asyncio.Condition()
        self._state = "new"

    async def start(self) -> None:
        """Start every runner before accepting requests; roll back partial startup."""
        if self._state != "new":
            raise RuntimeError("ACP pool already started or stopped")
        attempted: list[AcpRunner] = []
        try:
            for runner in self._runners:
                attempted.append(runner)
                await runner.start()
        except BaseException:
            self._state = "stopped"
            with anyio.CancelScope(shield=True):
                results = await asyncio.gather(*(runner.stop() for runner in attempted), return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    logger.error("ACP runner cleanup failed during pool startup")
            raise
        async with self._condition:
            self._available.extend(self._runners)
            self._state = "running"
            self._condition.notify_all()

    async def stop(self) -> None:
        """Reject waiting requests and stop all runners."""
        with anyio.CancelScope(shield=True):
            async with self._condition:
                if self._state == "stopped":
                    return
                self._state = "stopped"
                self._available.clear()
                self._condition.notify_all()
            results = await asyncio.gather(*(runner.stop() for runner in self._runners), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result

    @asynccontextmanager
    async def _lease(self) -> AsyncGenerator[AcpRunner, None]:
        async with self._condition:
            await self._condition.wait_for(lambda: bool(self._available) or self._state != "running")
            if self._state != "running":
                raise AcpStdioError("ACP pool is not running")
            runner = self._available.popleft()
        runner._diagnostic_request_id = diagnostic_request_id.get()
        if runner._diagnostic_request_id is not None:
            logger.info("runner_acquired request_id=%s runner_id=%s", runner._diagnostic_request_id,
                        runner._diagnostic_runner_id)
        try:
            yield runner
        finally:
            runner._diagnostic_request_id = None
            with anyio.CancelScope(shield=True):
                async with self._condition:
                    if self._state == "running":
                        self._available.append(runner)
                        self._condition.notify_all()

    async def get_agent_models(self) -> list[str]:
        async with self._lease() as runner:
            return await runner.get_agent_models()

    async def get_capabilities(self) -> dict[str, dict[str, Any] | None]:
        async with self._lease() as runner:
            return await runner.get_capabilities()

    async def discover_startup_options(self) -> tuple[
        dict[str, dict[str, Any] | None], dict[str, dict[str, Any] | None] | None, str
    ]:
        async with self._lease() as runner:
            return await runner.discover_startup_options()

    async def run_turn(
        self,
        prompt_blocks: Sequence[TextContentBlock | dict[str, Any]],
        mode_id: str | None = None,
        request_timeout: float = 300.0,
        *,
        model_id: str | None = None,
        effort: str | None = None,
    ) -> tuple[str, str, list[dict[str, Any]]]:
        async with self._lease() as runner:
            return await runner.run_turn(prompt_blocks, mode_id, request_timeout, model_id=model_id, effort=effort)

    async def run_turn_stream(
        self,
        prompt_blocks: Sequence[TextContentBlock | dict[str, Any]],
        mode_id: str | None = None,
        request_timeout: float = 300.0,
        *,
        model_id: str | None = None,
        effort: str | None = None,
    ) -> AsyncGenerator[TurnStreamEvent, None]:
        async with self._lease() as runner:
            async with aclosing(runner.run_turn_stream(
                prompt_blocks, mode_id, request_timeout, model_id=model_id, effort=effort
            )) as stream:
                async for event in stream:
                    yield event


# Standalone helpers for tests or one-off use (spawn per call)
async def get_agent_models(
    command: list[str],
    env: dict[str, str],
    workspace: str,
    *,
    timeout: float = 30.0,
    stderr_mode: Literal["inherit", "pipe", "devnull"] = "inherit",
    stderr_pipe_split: bool = False,
) -> list[str]:
    """
    Spawn ACP agent, call initialize and session/new, return list of model ids.
    Used when no per-worker runner exists (e.g. tests with mock runner).
    """
    env_full = dict(os.environ) | env
    work_dir = _resolved_workspace_dir(workspace)
    stderr_arg = _subprocess_stderr_arg(stderr_mode)
    proc, job = await _spawn_agent(command, env_full, work_dir, stderr_arg)
    assert proc.stdin and proc.stdout
    stderr_task: asyncio.Task[None] | None = None
    if stderr_mode == "pipe" and proc.stderr is not None:
        stderr_task = asyncio.create_task(
            _drain_stderr(proc.stderr, pipe_split=stderr_pipe_split)
        )
    try:
        init_result = await _request(
            proc.stdin,
            proc.stdout,
            0,
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "acpbox", "version": "0.1.0"},
            },
            timeout=timeout,
        )
        agent_name: str | None = None
        if isinstance(init_result.get("agentInfo"), dict):
            agent_name = init_result["agentInfo"].get("name")
        new_result = await _request(
            proc.stdin,
            proc.stdout,
            1,
            "session/new",
            {"cwd": work_dir, "mcpServers": []},
            timeout=timeout,
        )
        modes = new_result.get("modes")
        if isinstance(modes, dict):
            available = modes.get("availableModes")
            if isinstance(available, list) and len(available) > 0:
                ids = [str(m["id"]) for m in available if isinstance(m, dict) and m.get("id")]
                if ids:
                    return ids
        return [agent_name or "default"]
    finally:
        if job is not None:
            job.close()
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        if stderr_task:
            try:
                await asyncio.wait_for(stderr_task, timeout=3.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                stderr_task.cancel()
                try:
                    await stderr_task
                except asyncio.CancelledError:
                    pass


async def run_single_turn(
    command: list[str],
    env: dict[str, str],
    workspace: str,
    prompt_blocks: list[dict[str, Any]],
    *,
    mode_id: str | None = None,
    request_timeout: float = 300.0,
) -> tuple[str, str, list[dict[str, Any]]]:
    """
    Spawn ACP agent, run one turn, then terminate. Used when no per-worker runner exists.
    """
    runner = AcpRunner(command, env, workspace)
    await runner.start()
    try:
        return await runner.run_turn(prompt_blocks, mode_id, request_timeout)
    finally:
        await runner.stop()
