"""Configuration loaded from YAML file and environment variables."""

import json
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field


AcpStderrMode = Literal["inherit", "pipe", "devnull"]


def load_yaml_config(path: Path) -> dict[str, Any]:
    """Load an explicitly selected YAML file, failing if it is unavailable."""
    with open(path, encoding="utf-8") as f:
        try:
            data = yaml.safe_load(f)
        except yaml.YAMLError:
            raise ValueError("Invalid YAML configuration") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Configuration must be a mapping")
    for section in ("acp", "gateway"):
        if section in data and data[section] is not None and not isinstance(data[section], dict):
            raise ValueError(f"Configuration section {section} must be a mapping")
    return data


def _parse_list_from_env(v: list[str] | str) -> list[str]:
    """Parse list from env (JSON array string) or return as-is."""
    if isinstance(v, str):
        return json.loads(v)
    return v


def _parse_dict_from_env(v: dict[str, str] | str) -> dict[str, str]:
    """Parse dict from env (JSON object string) or return as-is."""
    if isinstance(v, str):
        return json.loads(v) if v.strip() else {}
    return v


class AcpConfig(BaseModel):
    """ACP agent process settings (stdio). Overridable via ACPBOX_ACP_* env."""

    processes: int = Field(
        default=1, ge=1, le=8,
        description="ACP processes per uvicorn worker (1-8). Env: ACPBOX_ACP_PROCESSES.",
    )
    command: list[str] = Field(
        default_factory=lambda: ["opencode", "acp"],
        description="Command to start the ACP agent (list of strings). Env: ACPBOX_ACP_COMMAND as JSON array.",
    )
    env: dict[str, str] = Field(
        default_factory=dict,
        description="Extra env for ACP process. Env: ACPBOX_ACP_ENV as JSON object.",
    )
    workspace: str = Field(
        default="./.acp-workspace",
        description="Directory passed as cwd to ACP session/new (resolved to absolute). Env: ACPBOX_ACP_WORKSPACE.",
    )
    stderr: AcpStderrMode = Field(
        default="inherit",
        description=(
            "Child process stderr: inherit (same as gateway), "
            "pipe (drain and discard), devnull (discard). Env: ACPBOX_ACP_STDERR."
        ),
    )
    stderr_pipe_split: bool = Field(
        default=False,
        description=(
            "Deprecated; pipe mode discards stderr regardless of this setting. "
            "Env: ACPBOX_ACP_STDERR_PIPE_SPLIT (1/true/yes)."
        ),
    )
    permission_policy: Literal["deny", "allow_once"] = Field(
        default="deny",
        description="ACP permission request policy. Env: ACPBOX_ACP_PERMISSION_POLICY.",
    )
    mode: str | None = Field(default=None, min_length=1, description="ACP mode. Env: ACPBOX_ACP_MODE.")
    default_effort: str | None = Field(
        default=None, min_length=1, description="Default effort. Env: ACPBOX_ACP_DEFAULT_EFFORT."
    )
    router_model: str | None = Field(
        default=None, min_length=1, description="Explicit router model ID. Env: ACPBOX_ACP_ROUTER_MODEL."
    )
    log_startup_options: bool = Field(
        default=True, description="Discover startup options. Env: ACPBOX_ACP_LOG_STARTUP_OPTIONS."
    )


class GatewayConfig(BaseModel):
    """Gateway HTTP server settings. Overridable via ACPBOX_GATEWAY_* env."""

    client_tools: bool = Field(default=True, description="Experimental client tool bridge. Env: ACPBOX_GATEWAY_CLIENT_TOOLS.")
    reject_agent_workspace_tool_paths: bool = Field(
        default=True, description="Reject agent workspace paths in client tool calls. "
        "Env: ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS.",
    )
    host: str = Field(default="127.0.0.1", description="Host to bind. Env: ACPBOX_GATEWAY_HOST.")
    port: int = Field(default=8080, ge=1, le=65535, description="Port for the gateway. Env: ACPBOX_GATEWAY_PORT.")
    workers: int = Field(
        default=1,
        ge=1,
        description="Uvicorn worker processes. Env: ACPBOX_GATEWAY_WORKERS.",
    )
    threads: int = Field(
        default=1,
        ge=1,
        description=(
            "Forwarded to uvicorn.run only if that release defines a matching parameter "
            "(today ASGI uvicorn uses asyncio, not an OS thread pool). Env: ACPBOX_GATEWAY_THREADS."
        ),
    )


class Config(BaseModel):
    """Root configuration: ACP + Gateway, with optional YAML file and env overrides."""

    acp: AcpConfig = Field(default_factory=AcpConfig)
    gateway: GatewayConfig = Field(default_factory=GatewayConfig)

    @classmethod
    def load(cls, config_path: str | Path | None = None) -> "Config":
        """
        Load config from optional YAML file and environment.
        Env vars take precedence over YAML.
        """
        path_str: str | None
        if config_path is not None:
            path_str = str(config_path)
        else:
            path_str = os.environ.get("ACPBOX_CONFIG_PATH") or os.environ.get("CONFIG_PATH")

        path = Path(path_str).resolve() if path_str else None
        yaml_data = load_yaml_config(path) if path else {}

        acp_data: dict[str, Any] = dict(yaml_data.get("acp", {}) or {})
        gateway_data: dict[str, Any] = dict(yaml_data.get("gateway", {}) or {})

        def _env_get(*names: str) -> str | None:
            for n in names:
                if n in os.environ:
                    return os.environ.get(n)
            return None

        # ACP overrides
        processes_raw = _env_get("ACPBOX_ACP_PROCESSES", "ACP_PROCESSES")
        if processes_raw is not None and processes_raw.strip():
            acp_data["processes"] = int(processes_raw)
        startup_options_raw = _env_get("ACPBOX_ACP_LOG_STARTUP_OPTIONS", "ACP_LOG_STARTUP_OPTIONS")
        if startup_options_raw is not None and startup_options_raw.strip():
            acp_data["log_startup_options"] = startup_options_raw.strip()
        for key in ("mode", "default_effort", "router_model"):
            raw = _env_get(f"ACPBOX_ACP_{key.upper()}", f"ACP_{key.upper()}")
            if raw is not None and raw.strip():
                acp_data[key] = raw.strip()
        permission_policy = _env_get("ACPBOX_ACP_PERMISSION_POLICY", "ACP_PERMISSION_POLICY")
        if permission_policy is not None:
            acp_data["permission_policy"] = permission_policy.strip().lower()
        acp_command_raw = _env_get("ACPBOX_ACP_COMMAND", "ACP_COMMAND")
        if acp_command_raw is not None:
            if acp_command_raw.strip():
                acp_data["command"] = _parse_list_from_env(acp_command_raw)

        acp_env_raw = _env_get("ACPBOX_ACP_ENV", "ACP_ENV")
        if acp_env_raw is not None:
            acp_data["env"] = _parse_dict_from_env(acp_env_raw)

        acp_workspace_raw = _env_get("ACPBOX_ACP_WORKSPACE", "ACP_WORKSPACE")
        if acp_workspace_raw is not None:
            acp_data["workspace"] = acp_workspace_raw

        acp_stderr_raw = _env_get("ACPBOX_ACP_STDERR", "ACP_STDERR")
        if acp_stderr_raw is not None and str(acp_stderr_raw).strip():
            acp_data["stderr"] = str(acp_stderr_raw).strip().lower()

        acp_stderr_split_raw = _env_get("ACPBOX_ACP_STDERR_PIPE_SPLIT", "ACP_STDERR_PIPE_SPLIT")
        if acp_stderr_split_raw is not None and str(acp_stderr_split_raw).strip():
            v = str(acp_stderr_split_raw).strip().lower()
            acp_data["stderr_pipe_split"] = v in ("1", "true", "yes", "on")

        # Gateway overrides
        client_tools_raw = _env_get("ACPBOX_GATEWAY_CLIENT_TOOLS", "GATEWAY_CLIENT_TOOLS")
        if client_tools_raw is not None and client_tools_raw.strip():
            gateway_data["client_tools"] = client_tools_raw.strip()
        guard_raw = _env_get("ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS", "GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS")
        if guard_raw is not None and guard_raw.strip():
            gateway_data["reject_agent_workspace_tool_paths"] = guard_raw.strip()
        gateway_host_raw = _env_get("ACPBOX_GATEWAY_HOST", "GATEWAY_HOST")
        if gateway_host_raw is not None:
            gateway_data["host"] = gateway_host_raw

        gateway_port_raw = _env_get("ACPBOX_GATEWAY_PORT", "GATEWAY_PORT")
        if gateway_port_raw is not None and gateway_port_raw.strip():
            gateway_data["port"] = int(gateway_port_raw)

        gateway_workers_raw = _env_get("ACPBOX_GATEWAY_WORKERS", "GATEWAY_WORKERS")
        if gateway_workers_raw is not None and gateway_workers_raw.strip():
            gateway_data["workers"] = int(gateway_workers_raw)

        gateway_threads_raw = _env_get("ACPBOX_GATEWAY_THREADS", "GATEWAY_THREADS")
        if gateway_threads_raw is not None and gateway_threads_raw.strip():
            gateway_data["threads"] = int(gateway_threads_raw)

        return cls(acp=AcpConfig(**acp_data), gateway=GatewayConfig(**gateway_data))
