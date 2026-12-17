"""Request diagnostics cover completed HTTP responses without logging content."""

import logging

import pytest
from starlette.testclient import TestClient

from acpbox.diagnostics import RequestDiagnostics
from acpbox.main import create_app


def test_request_diagnostics_records_response_without_private_input(caplog):
    """A rejected request receives a unique diagnostic event without its body."""
    app = create_app()
    caplog.set_level(logging.INFO, logger="acpbox.diagnostics")
    client = TestClient(app, raise_server_exceptions=False)
    for _ in range(2):
        response = client.post("/v1/responses", json={"input": "private-marker"})
        assert response.status_code == 400
    events = [r for r in caplog.records if r.name == "acpbox.diagnostics"]
    assert len(events) == 2
    assert all("route=responses" in r.message and "status=400" in r.message for r in events)
    assert all("private-marker" not in r.message for r in events)
    assert events[0].request_id != events[1].request_id


@pytest.mark.asyncio
async def test_stream_failure_is_not_reported_as_completed(caplog):
    """An error after response headers is recorded without its exception text."""
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"data", "more_body": True})
        raise RuntimeError("private-marker")

    async def send(message):
        pass

    caplog.set_level(logging.INFO, logger="acpbox.diagnostics")
    middleware = RequestDiagnostics(app)
    with pytest.raises(RuntimeError):
        await middleware({"type": "http", "path": "/v1/chat/completions", "method": "POST"}, None, send)
    event = caplog.records[-1].message
    assert "status=200" in event and "outcome=error" in event
    assert "private-marker" not in event
