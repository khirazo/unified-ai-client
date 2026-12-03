"""Unit tests for acpbox.config."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from acpbox.config import Config, load_yaml_config


def test_client_tools_defaults_disabled(monkeypatch):
    """Client tool conversion is disabled unless explicitly configured."""
    monkeypatch.delenv("ACPBOX_GATEWAY_CLIENT_TOOLS", raising=False)
    monkeypatch.delenv("GATEWAY_CLIENT_TOOLS", raising=False)
    assert Config().gateway.client_tools is False


def test_client_tools_environment_overrides_yaml(monkeypatch, tmp_path):
    """The environment can enable client tools over a disabled YAML setting."""
    path = tmp_path / "config.yaml"
    path.write_text("gateway:\n  client_tools: false\n", encoding="utf-8")
    monkeypatch.setenv("ACPBOX_GATEWAY_CLIENT_TOOLS", "true")
    assert Config.load(path).gateway.client_tools is True


def test_client_tools_rejects_invalid_environment(monkeypatch):
    """A typo in the opt-in must not silently enable or disable the feature."""
    monkeypatch.setenv("ACPBOX_GATEWAY_CLIENT_TOOLS", "maybe")
    with pytest.raises(ValidationError):
        Config.load()


def test_empty_client_tools_environment_preserves_yaml(monkeypatch, tmp_path):
    """An empty Compose override does not erase the YAML setting."""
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
    """Empty Compose overrides do not erase configured mode and router values."""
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


def test_load_yaml_config_missing_file():
    """Missing file returns empty dict."""
    assert load_yaml_config(Path("/nonexistent/path/config.yaml")) == {}


def test_config_load_defaults(monkeypatch):
    """Config.load() with no file uses defaults from env/pydantic."""
    monkeypatch.delenv("ACPBOX_CONFIG_PATH", raising=False)
    monkeypatch.delenv("ACPBOX_GATEWAY_WORKERS", raising=False)
    monkeypatch.delenv("ACPBOX_GATEWAY_THREADS", raising=False)
    config = Config.load()
    assert config.gateway.port == 8080
    assert config.gateway.host == "0.0.0.0"
    assert config.gateway.workers == 1
    assert config.gateway.threads == 1
    assert config.acp.command
    assert config.acp.workspace == "./workspace"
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
