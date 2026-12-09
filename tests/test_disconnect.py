"""Client disconnect handling before an HTTP response begins."""

import asyncio
import json
from types import SimpleNamespace

import pytest
import httpx

from acpbox.routes.disconnect import until_disconnect
from tests.unit.test_acp_stdio import _make_runner, _read_trace


CASES = [
    ("/v1/chat/completions", {"model": "router", "messages": [{"role": "user", "content": "hello"}]}),
    ("/v1/chat/completions", {"model": "router", "messages": [{"role": "user", "content": "hello"}], "stream": True}),
    ("/v1/chat/completions", {"model": "router", "messages": [{"role": "user", "content": "hello"}], "tools": []}),
    ("/v1/chat/completions", {"model": "router", "messages": [{"role": "user", "content": "hello"}], "tools": [], "stream": True}),
    ("/v1/responses", {"model": "router", "input": "hello"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path,payload", CASES)
@pytest.mark.parametrize("queued", [False, True])
async def test_disconnect_cancels_pending_turn_without_disturbing_other_work(app, path, payload, queued):
    """A disconnected request cancels its own pending or active ACP operation."""
    app.state.config.gateway.client_tools = True
    lock = asyncio.Lock()
    entered = asyncio.Event()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def operation():
        entered.set()
        try:
            async with lock:
                started.set()
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def run_turn(*args, **kwargs):
        await operation()
        return "reply", "end_turn", []

    async def run_turn_stream(*args, **kwargs):
        await operation()
        yield ("done", "end_turn")

    app.state.runner = SimpleNamespace(run_turn=run_turn, run_turn_stream=run_turn_stream)
    if queued:
        await lock.acquire()
    events = asyncio.Queue()
    await events.put({"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False})

    async def receive():
        return await events.get()

    async def send(message):
        pass

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
             "http_version": "1.1", "method": "POST", "scheme": "http", "path": path,
             "raw_path": path.encode(), "query_string": b"", "headers": [(b"content-type", b"application/json")],
             "client": ("127.0.0.1", 1), "server": ("test", 80), "root_path": ""}
    task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if not queued:
            await asyncio.wait_for(started.wait(), 2)
        await events.put({"type": "http.disconnect"})
        await asyncio.wait_for(cancelled.wait(), 1)
        if queued:
            assert lock.locked()
            assert not started.is_set()
    finally:
        if queued and lock.locked():
            lock.release()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_simultaneous_disconnect_and_completion_prefers_disconnect():
    """A completion racing a disconnect does not return a response to a closed client."""
    async def receive():
        return {"type": "http.disconnect"}

    async def complete():
        return "completed"

    with pytest.raises(asyncio.CancelledError):
        await until_disconnect(SimpleNamespace(receive=receive), complete())


@pytest.mark.asyncio
@pytest.mark.parametrize("path,payload", CASES)
async def test_disconnect_during_agent_turn_recovers_for_next_request(app, tmp_path, path, payload):
    """A disconnected active ACP turn stops its process and the next request recovers."""
    app.state.config.gateway.client_tools = True
    runner, trace = _make_runner(tmp_path, "delayed_prompt", router_model="router")
    await runner.start()
    original = runner._proc
    app.state.runner = runner
    events = asyncio.Queue()
    await events.put({"type": "http.request", "body": json.dumps(payload).encode(), "more_body": False})

    async def receive():
        return await events.get()

    async def send(message):
        pass

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
             "http_version": "1.1", "method": "POST", "scheme": "http", "path": path,
             "raw_path": path.encode(), "query_string": b"", "headers": [(b"content-type", b"application/json")],
             "client": ("127.0.0.1", 1), "server": ("test", 80), "root_path": ""}
    task = asyncio.create_task(app(scope, receive, send))
    try:
        for _ in range(100):
            if trace.exists() and any(item.get("method") == "session/prompt" for item in _read_trace(trace)):
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail("ACP prompt did not start")
        await events.put({"type": "http.disconnect"})
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)
        assert original.returncode is not None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await asyncio.wait_for(client.get("/v1/models"), 5)
        assert response.status_code == 200
        assert runner._proc is not original
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runner.stop()
