"""Unit tests for acpbox.config."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from acpbox.config import Config, load_yaml_config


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
