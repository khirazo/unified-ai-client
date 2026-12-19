"""Request diagnostics cover completed HTTP responses without logging content."""

import asyncio
import logging

import pytest
from starlette.testclient import TestClient

from acpbox.acp_stdio import AcpStdioError
from acpbox.diagnostics import RequestDiagnostics
from acpbox.main import create_app


@pytest.mark.asyncio
@pytest.mark.parametrize("path,body", [
    ("/v1/chat/completions", {"model": "model-a", "messages": [{"role": "user", "content": "private-marker"}]}),
    ("/v1/chat/completions", {"model": "model-a", "messages": [{"role": "user", "content": "private-marker"}],
                               "stream": True}),
    ("/v1/chat/completions", {"model": "model-a", "messages": [{"role": "user", "content": "private-marker"}],
                               "stream": True, "tool_choice": "none"}),
    ("/v1/responses", {"model": "model-a", "input": "private-marker"}),
])
async def test_permission_decision_correlates_to_http_completion(tmp_path, caplog, path, body):
    """Permission decisions and completion share the request and leased runner identifiers."""
    import httpx
    from acpbox.acp_stdio import AcpRunnerPool
    from tests.unit.test_acp_stdio import _make_runner

    runner, _ = _make_runner(tmp_path, "stream_permission", permission_policy="allow_once", router_model="model-a")
    pool = AcpRunnerPool([runner])
    app = create_app()
    app.state.runner = pool
    caplog.set_level(logging.INFO, logger="acpbox.acp_stdio")
    caplog.set_level(logging.INFO, logger="acpbox.diagnostics")
    await pool.start()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(path, json=body)
        assert response.status_code == 200, response.text
    finally:
        await pool.stop()
    completion = next(r for r in caplog.records if r.name == "acpbox.diagnostics")
    acquisition = next(r.message for r in caplog.records if "runner_acquired" in r.message)
    decision = next(r.message for r in caplog.records if "ACP permission decision" in r.message)
    assert f"request_id={completion.request_id}" in acquisition
    assert f"request_id={completion.request_id}" in decision
    assert acquisition.split("runner_id=")[1] == decision.split("runner_id=")[1].split()[0]
    assert "private-marker" not in decision and "grant-123" not in decision
    decisions = [r.message for r in caplog.records if "ACP permission decision" in r.message]
    assert len(decisions) == 2
    assert all(f"request_id={completion.request_id}" in message for message in decisions)


@pytest.mark.asyncio
async def test_concurrent_requests_keep_runner_correlations_separate(tmp_path, caplog):
    """Concurrent turns associate each permission decision with its own lease and completion."""
    import httpx
    from acpbox.acp_stdio import AcpRunnerPool
    from tests.unit.test_acp_stdio import _make_runner

    runners = []
    for index in range(2):
        directory = tmp_path / str(index)
        directory.mkdir()
        runner, _ = _make_runner(directory, router_model="model-a")
        runners.append(runner)
    pool = AcpRunnerPool(runners)
    app = create_app()
    app.state.runner = pool
    caplog.set_level(logging.INFO, logger="acpbox.acp_stdio")
    caplog.set_level(logging.INFO, logger="acpbox.diagnostics")
    await pool.start()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            body = {"model": "model-a", "messages": [{"role": "user", "content": "hello"}]}
            responses = await asyncio.gather(*(client.post("/v1/chat/completions", json=body) for _ in range(2)))
        assert all(response.status_code == 200 for response in responses)
    finally:
        await pool.stop()
    completions = {r.request_id for r in caplog.records if r.name == "acpbox.diagnostics"}
    acquisitions = [r.message for r in caplog.records if "runner_acquired" in r.message]
    decisions = [r.message for r in caplog.records if "ACP permission decision" in r.message]
    assert len(completions) == len(acquisitions) == len(decisions) == 2
    for acquisition in acquisitions:
        fields = dict(field.split("=", 1) for field in acquisition.split()[1:])
        assert fields["request_id"] in completions
        assert sum(f"request_id={fields['request_id']}" in decision and
                   f"runner_id={fields['runner_id']}" in decision for decision in decisions) == 1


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
