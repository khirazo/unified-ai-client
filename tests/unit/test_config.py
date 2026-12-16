"""Unit tests for acpbox.config."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from acpbox.config import Config, load_yaml_config


def test_workspace_path_guard_configuration(monkeypatch, tmp_path):
    """The path guard defaults on and can be disabled in YAML or the environment."""
    assert Config().gateway.reject_agent_workspace_tool_paths is True
    path = tmp_path / "config.yaml"
    path.write_text("gateway:\n  reject_agent_workspace_tool_paths: false\n", encoding="utf-8")
    monkeypatch.delenv("ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS", raising=False)
    monkeypatch.delenv("GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS", raising=False)
    assert Config.load(path).gateway.reject_agent_workspace_tool_paths is False
    monkeypatch.setenv("ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS", "true")
    assert Config.load(path).gateway.reject_agent_workspace_tool_paths is True
    path.write_text("gateway:\n  reject_agent_workspace_tool_paths: true\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS", "false")
    assert Config.load(path).gateway.reject_agent_workspace_tool_paths is False
    monkeypatch.setenv("ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS", "invalid")
    with pytest.raises(ValidationError):
        Config.load(path)


def test_process_pool_size_defaults_to_one():
    """Existing installations continue to run one ACP process per worker."""
    assert Config().acp.processes == 1


def test_process_pool_size_environment_overrides_yaml(monkeypatch, tmp_path):
    """The ACP process count can be configured per worker."""
    path = tmp_path / "config.yaml"
    path.write_text("acp:\n  processes: 2\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_ACP_PROCESSES", "3")
    assert Config.load(path).acp.processes == 3


@pytest.mark.parametrize("size", [0, 9])
def test_process_pool_size_rejects_out_of_range(size):
    """Invalid process counts are rejected before startup."""
    with pytest.raises(ValidationError):
        Config(acp={"processes": size})


def test_startup_options_default_enabled():
    assert Config().acp.log_startup_options is True


def test_startup_options_environment_overrides_yaml(monkeypatch, tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("acp:\n  log_startup_options: true\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_ACP_LOG_STARTUP_OPTIONS", "false")
    assert Config.load(path).acp.log_startup_options is False


def test_startup_options_invalid_environment_is_rejected(monkeypatch):
    monkeypatch.setenv("ACPBOX_ACP_LOG_STARTUP_OPTIONS", "maybe")
    with pytest.raises(ValidationError):
        Config.load()


def test_example_config_uses_codex_acp_command(monkeypatch):
    """The distributed YAML template selects the Codex ACP adapter."""
    monkeypatch.delenv("ACPBOX_ACP_COMMAND", raising=False)
    monkeypatch.delenv("ACP_COMMAND", raising=False)
    config_path = Path(__file__).parents[2] / "config.example.yaml"

    assert Config.load(config_path).acp.command == [
        "npx",
        "-y",
        "@agentclientprotocol/codex-acp@2.5.0",
    ]


def test_client_tools_defaults_enabled(monkeypatch):
    """Client tool conversion is enabled unless explicitly disabled."""
    monkeypatch.delenv("ACPBOX_GATEWAY_CLIENT_TOOLS", raising=False)
    monkeypatch.delenv("GATEWAY_CLIENT_TOOLS", raising=False)
    assert Config().gateway.client_tools is True


def test_client_tools_can_be_disabled_in_yaml_and_environment(monkeypatch, tmp_path):
    """Explicit settings disable client tools, with the environment taking precedence."""
    path = tmp_path / "config.yaml"
    path.write_text("gateway:\n  client_tools: false\n", encoding="utf-8")
    monkeypatch.delenv("ACPBOX_GATEWAY_CLIENT_TOOLS", raising=False)
    monkeypatch.delenv("GATEWAY_CLIENT_TOOLS", raising=False)
    assert Config.load(path).gateway.client_tools is False
    path.write_text("gateway:\n  client_tools: true\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_GATEWAY_CLIENT_TOOLS", "false")
    assert Config.load(path).gateway.client_tools is False


def test_client_tools_environment_overrides_yaml(monkeypatch, tmp_path):
    """The environment can enable client tools over a disabled YAML setting."""
    path = tmp_path / "config.yaml"
    path.write_text("gateway:\n  client_tools: false\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_GATEWAY_CLIENT_TOOLS", "true")
    assert Config.load(path).gateway.client_tools is True


def test_client_tools_rejects_invalid_environment(monkeypatch):
    """A typo must not silently enable or disable the feature."""
    monkeypatch.setenv("ACPBOX_GATEWAY_CLIENT_TOOLS", "maybe")
    with pytest.raises(ValidationError):
        Config.load()


def test_empty_client_tools_environment_preserves_yaml(monkeypatch, tmp_path):
    """An empty environment override does not erase the YAML setting."""
    path = tmp_path / "config.yaml"
    path.write_text("gateway:\n  client_tools: true\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_GATEWAY_CLIENT_TOOLS", "")
    assert Config.load(path).gateway.client_tools is True


def test_acp_selection_settings_from_environment(monkeypatch):
    """Operators can select a mode, default effort and explicit router alias."""
    monkeypatch.setenv("ACPBOX_ACP_MODE", "ask")
    monkeypatch.setenv("ACPBOX_ACP_DEFAULT_EFFORT", "high")
    monkeypatch.setenv("ACPBOX_ACP_ROUTER_MODEL", "bob-auto")
    config = Config.load()
    assert (config.acp.mode, config.acp.default_effort, config.acp.router_model) == ("ask", "high", "bob-auto")


def test_empty_selection_environment_preserves_yaml(monkeypatch, tmp_path):
    """Empty environment overrides do not erase configured mode and router values."""
    path = tmp_path / "config.yaml"
    path.write_text("acp:\n  mode: ask\n  router_model: bob-auto\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_ACP_MODE", "")
    monkeypatch.setenv("ACPBOX_ACP_ROUTER_MODEL", "")
    config = Config.load(path)
    assert config.acp.mode == "ask"
    assert config.acp.router_model == "bob-auto"


def test_permission_policy_defaults_to_deny(monkeypatch):
    monkeypatch.delenv("ACPBOX_ACP_PERMISSION_POLICY", raising=False)
    monkeypatch.delenv("ACP_PERMISSION_POLICY", raising=False)
    assert Config.load().acp.permission_policy == "deny"


def test_permission_policy_environment_overrides_yaml(monkeypatch, tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("acp:\n  permission_policy: deny\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_ACP_PERMISSION_POLICY", "allow_once")
    assert Config.load(path).acp.permission_policy == "allow_once"


def test_permission_policy_rejects_invalid_value(monkeypatch):
    monkeypatch.setenv("ACPBOX_ACP_PERMISSION_POLICY", "allow_always")
    with pytest.raises(ValidationError):
        Config.load()


def test_load_yaml_config_missing_file(tmp_path):
    """An explicitly selected missing file must not silently use defaults."""
    with pytest.raises(FileNotFoundError):
        load_yaml_config(tmp_path / "missing.yaml")


def test_explicit_missing_config_path_fails(monkeypatch, tmp_path):
    monkeypatch.setenv("ACPBOX_CONFIG_PATH", str(tmp_path / "missing.yaml"))
    with pytest.raises(FileNotFoundError):
        Config.load()


@pytest.mark.parametrize("content", ["acp: [private-marker", "[]", "acp: []"])
def test_invalid_yaml_config_is_rejected_without_contents(tmp_path, content):
    path = tmp_path / "invalid.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError) as error:
        Config.load(path)
    assert "private-marker" not in str(error.value)


def test_explicit_all_interfaces_is_allowed(monkeypatch):
    monkeypatch.setenv("ACPBOX_GATEWAY_HOST", "0.0.0.0")
    assert Config.load().gateway.host == "0.0.0.0"


def test_config_load_defaults(monkeypatch):
    """Config.load() with no file uses defaults from env/pydantic."""
    monkeypatch.delenv("ACPBOX_CONFIG_PATH", raising=False)
    monkeypatch.delenv("ACPBOX_GATEWAY_WORKERS", raising=False)
    monkeypatch.delenv("ACPBOX_GATEWAY_THREADS", raising=False)
    config = Config.load()
    assert config.gateway.port == 8080
    assert config.gateway.host == "127.0.0.1"
    assert config.gateway.workers == 1
    assert config.gateway.threads == 1
    assert config.acp.command
    assert config.acp.workspace == "./.acp-workspace"
    assert config.acp.stderr == "inherit"
    assert config.acp.stderr_pipe_split is False


def test_gateway_workers_from_env(monkeypatch):
    """GATEWAY_WORKERS overrides defaults."""
    monkeypatch.delenv("ACPBOX_CONFIG_PATH", raising=False)
    monkeypatch.delenv("ACPBOX_GATEWAY_THREADS", raising=False)
    monkeypatch.setenv("ACPBOX_GATEWAY_WORKERS", "4")
    config = Config.load()
    assert config.gateway.workers == 4


def test_acp_stderr_from_env(monkeypatch):
    """ACPBOX_ACP_STDERR and ACPBOX_ACP_STDERR_PIPE_SPLIT override acp stderr settings."""
    monkeypatch.delenv("ACPBOX_CONFIG_PATH", raising=False)
    monkeypatch.setenv("ACPBOX_ACP_STDERR", "pipe")
    monkeypatch.setenv("ACPBOX_ACP_STDERR_PIPE_SPLIT", "1")
    config = Config.load()
    assert config.acp.stderr == "pipe"
    assert config.acp.stderr_pipe_split is True


def test_gateway_threads_from_env(monkeypatch):
    """GATEWAY_THREADS overrides defaults."""
    monkeypatch.delenv("ACPBOX_CONFIG_PATH", raising=False)
    monkeypatch.delenv("ACPBOX_GATEWAY_WORKERS", raising=False)
    monkeypatch.setenv("ACPBOX_GATEWAY_THREADS", "8")
    config = Config.load()
    assert config.gateway.threads == 8
