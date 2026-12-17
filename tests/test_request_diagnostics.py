"""Request diagnostics cover completed HTTP responses without logging content."""

import asyncio
import logging

import pytest
from starlette.testclient import TestClient

from acpbox.acp_stdio import AcpStdioError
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
    assert all("result=input_rejected" in r.message for r in events)


@pytest.mark.parametrize("path,body", [
    ("/v1/chat/completions", {"model": "test", "messages": [{"role": "user", "content": "private-marker"}]}),
    ("/v1/responses", {"model": "test", "input": "private-marker"}),
])
@pytest.mark.parametrize("code,result", [
    ("acp_timeout", "timeout"), ("acp_eof", "acp_error"),
    ("server_error", "acp_error"), ("private-unknown-code", "acp_error"),
])
def test_agent_failure_is_classified_without_leaking_details(caplog, path, body, code, result):
    """Transport failures retain their category after HTTP error conversion."""
    class FailingRunner:
        async def run_turn(self, **kwargs):
            raise AcpStdioError("private-marker", code)

    app = create_app()
    app.state.runner = FailingRunner()
    caplog.set_level(logging.INFO, logger="acpbox.diagnostics")
    response = TestClient(app, raise_server_exceptions=False).post(path, json=body)
    assert response.status_code == 503
    event = [r.message for r in caplog.records if r.name == "acpbox.diagnostics"][-1]
    assert f"result={result}" in event
    assert "private-marker" not in event
    assert "private-unknown-code" not in event


@pytest.mark.parametrize("before_start", [True, False])
def test_stream_agent_timeout_records_phase(caplog, before_start):
    """A stream timeout is classified on either side of response start."""
    class FailingRunner:
        async def run_turn_stream(self, **kwargs):
            if not before_start:
                yield "text", "private-marker"
            raise AcpStdioError("private-marker", "acp_timeout")

    app = create_app()
    app.state.runner = FailingRunner()
    caplog.set_level(logging.INFO, logger="acpbox.diagnostics")
    response = TestClient(app, raise_server_exceptions=False).post(
        "/v1/chat/completions", json={"model": "test", "messages": [{"role": "user", "content": "hello"}],
                                       "stream": True},
    )
    assert response.status_code == (503 if before_start else 200)
    event = [r.message for r in caplog.records if r.name == "acpbox.diagnostics"][-1]
    assert "result=timeout" in event
    assert f"phase={'before_response' if before_start else 'after_response'}" in event
    assert "private-marker" not in event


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


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,expected", [("success", "success"), ("incomplete", "incomplete"),
                                           ("cancel", "cancelled")])
async def test_response_completion_classification(caplog, kind, expected):
    """Normal completion, incomplete output and cancellation remain distinct."""
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        if kind == "cancel":
            raise asyncio.CancelledError()
        await send({"type": "http.response.body", "body": b"", "more_body": kind == "incomplete"})

    async def send(message):
        pass

    caplog.set_level(logging.INFO, logger="acpbox.diagnostics")
    middleware = RequestDiagnostics(app)
    scope = {"type": "http", "path": "/v1/chat/completions", "method": "POST"}
    if kind == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await middleware(scope, None, send)
    else:
        await middleware(scope, None, send)
    assert f"result={expected} phase=after_response" in caplog.records[-1].message


@pytest.mark.parametrize("code,expected", [
    ("invalid_model", "input_rejected"), ("tool_bridge_agent_workspace_path", "tool_rejected"),
    ("private-code", "error"),
])
def test_http_error_categories_are_bounded(caplog, code, expected):
    """Known HTTP errors are classified and unknown codes remain private."""
    from fastapi import HTTPException
    from acpbox.errors import openai_error_body

    app = create_app()

    @app.post("/v1/responses")
    async def fail():
        raise HTTPException(status_code=502, detail=openai_error_body("private", code))

    # Register the test route before the existing endpoint.
    app.router.routes.insert(0, app.router.routes.pop())
    caplog.set_level(logging.INFO, logger="acpbox.diagnostics")
    response = TestClient(app).post("/v1/responses")
    assert response.status_code == 502
    assert f"result={expected}" in caplog.records[-1].message
    assert "private-code" not in caplog.records[-1].message
