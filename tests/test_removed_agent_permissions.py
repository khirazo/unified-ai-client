"""Contracts for the retired agent-specific configuration API."""

import pytest
from starlette.testclient import TestClient

from acpbox.acp_stdio import AcpStdioError
from acpbox.main import create_app


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/v1/agent"),
    ("GET", "/v1/agent/permissions"),
    ("PUT", "/v1/agent/permissions"),
    ("PATCH", "/v1/agent/permissions"),
])
def test_retired_agent_config_endpoints_do_not_modify_files(method, path, tmp_path, monkeypatch):
    """Removed endpoints return OpenAI-shaped 404 without altering native configuration."""
    config = tmp_path / "opencode.json"
    config.write_text('{"permission":{"read":"allow"}}', encoding="utf-8")
    monkeypatch.setenv("ACPBOX_ACP_COMMAND", '["opencode", "acp"]')
    monkeypatch.setenv("ACPBOX_ACP_WORKSPACE", str(tmp_path))
    app = create_app()
    response = TestClient(app).request(method, path, json={})
    assert response.status_code == 404
    assert set(response.json()["error"]) >= {"code", "message"}
    assert config.read_text(encoding="utf-8") == '{"permission":{"read":"allow"}}'
    assert "/v1/agent/capabilities" in app.openapi()["paths"]


def test_capabilities_preserves_acp_error_contract():
    """Capability discovery still maps agent failures to OpenAI-shaped errors."""
    class FailingRunner:
        async def get_capabilities(self):
            raise AcpStdioError("Agent unavailable", "acp_eof")

    app = create_app()
    app.state.runner = FailingRunner()
    response = TestClient(app).get("/v1/agent/capabilities")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "acp_eof"
