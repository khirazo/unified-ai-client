"""Tests for POST /v1/chat/completions (stateless) via mocked per-worker runner."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from acpbox.acp_stdio import AcpRunnerPool, AcpStdioError
from tests.unit.test_acp_pool import FakeRunner
from tests.unit.test_acp_stdio import _make_runner, _read_trace


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("guard_enabled", [True, False])
def test_workspace_path_guard_can_be_disabled(client, monkeypatch, tmp_path, stream, guard_enabled):
    """The guard rejects agent paths by default and permits them when disabled."""
    config = client.app.state.config
    config.gateway.client_tools = True
    if not guard_enabled:
        config.gateway.reject_agent_workspace_tool_paths = False
    config.acp.workspace = str(tmp_path)

    async def fake_stream(**kwargs):
        call = {"name": "read", "arguments": {"path": str(tmp_path / "secret")}}
        yield "text", f"<tool_call>{json.dumps(call)}</tool_call>"
        yield "done", "end_turn"

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", fake_stream)
    tool = {"type": "function", "function": {"name": "read", "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}
    response = client.post("/v1/chat/completions", json={"model": "router", "stream": stream,
        "messages": [{"role": "user", "content": "Read"}], "tools": [tool]})
    if guard_enabled:
        assert response.status_code == 502
        assert response.json()["error"]["code"] == "tool_bridge_agent_workspace_path"
        assert str(tmp_path) not in response.text
    else:
        assert response.status_code == 200
        assert '"tool_calls"' in response.text


@pytest.mark.asyncio
async def test_chat_stream_can_complete_while_another_chat_is_running(app):
    """A second ACP process lets a streaming request finish during a long turn."""
    slow, fast = FakeRunner("slow"), FakeRunner("fast")
    fast.release.set()
    pool = AcpRunnerPool([slow, fast])
    await pool.start()
    app.state.runner = pool
    pending = None
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            request = {"model": "router", "messages": [{"role": "user", "content": "hello"}]}
            pending = asyncio.create_task(client.post("/v1/chat/completions", json=request))
            await asyncio.wait_for(slow.entered.wait(), 1)
            response = await asyncio.wait_for(
                client.post("/v1/chat/completions", json={**request, "stream": True}), 1
            )
            assert response.status_code == 200
            assert "fast" in response.text
            assert "data: [DONE]" in response.text
            assert not pending.done()
            slow.release.set()
            assert (await asyncio.wait_for(pending, 1)).status_code == 200
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await pool.stop()


@pytest.mark.parametrize("endpoint,stream", [("chat", False), ("chat", True), ("responses", False)])
@pytest.mark.asyncio
async def test_common_tool_policy_is_sent_to_fake_acp_agent(app, tmp_path, endpoint, stream):
    """Ordinary requests deliver the advisory instruction in session/prompt."""
    runner, trace = _make_runner(tmp_path, router_model="router")
    await runner.start()
    app.state.runner = runner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            if endpoint == "chat":
                response = await client.post("/v1/chat/completions", json={"model": "router", "stream": stream,
                    "messages": [{"role": "user", "content": "Translate hello"}]})
            else:
                response = await client.post("/v1/responses", json={"model": "router", "input": "Translate hello"})
        assert response.status_code == 200
        prompt = next(m for m in _read_trace(trace) if m.get("method") == "session/prompt")
        text = prompt["params"]["prompt"][0]["text"]
        assert "Do not use your own tools" in text
        assert "separate contexts" in text
        assert "Translate hello" in text
    finally:
        await runner.stop()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("choice", ["auto", "none"])
def test_client_tool_policy_reaches_agent_without_changing_selection(client, monkeypatch, stream, choice):
    """Tool selection controls the advertised tools in both Chat response formats."""
    client.app.state.config.gateway.client_tools = True
    prompts = []

    async def fake_stream(prompt_blocks, **kwargs):
        prompts.append(prompt_blocks[0].text)
        yield ("text", "Normal answer")
        yield ("done", "end_turn")

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", fake_stream)
    tool = {"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}
    response = client.post("/v1/chat/completions", json={"model": "router", "stream": stream,
        "messages": [{"role": "user", "content": "Hello"}], "tools": [tool], "tool_choice": choice})
    assert response.status_code == 200
    instruction, data = prompts[0].split("\n", 1)
    assert "Do not use your own tools" in instruction
    assert "separate contexts" in instruction
    assert "Do not invent tool results" in instruction
    assert json.loads(data)["tools"] == ([tool] if choice == "auto" else [])
    assert "Normal answer" in response.text


@pytest.mark.parametrize("payload", [
    {"tools": []}, {"tool_choice": "auto"}, {"parallel_tool_calls": False},
    {"stream_options": {"include_usage": True}},
    {"messages": [{"role": "tool", "tool_call_id": "call_a", "content": "done"}]},
    {"messages": [{"role": "assistant", "tool_calls": []}]},
])
def test_tool_inputs_remain_rejected_before_bridge_is_connected(client, monkeypatch, payload):
    """Reserved tool input must never reach the ACP runner yet."""
    async def unexpected(*args, **kwargs):
        raise AssertionError("Runner must not be called")

    monkeypatch.setattr(client.app.state.runner, "run_turn", unexpected)
    request = {"model": "router", "messages": [{"role": "user", "content": "hello"}], **payload}
    response = client.post("/v1/chat/completions", json=request)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"


def test_enabled_non_streaming_tool_call_and_result_roundtrip(client, monkeypatch):
    """A client can receive one call and submit its matching result."""
    client.app.state.config.gateway.client_tools = True
    prompts = []

    async def fake_stream(prompt_blocks, **kwargs):
        prompts.append(prompt_blocks[0].text)
        if len(prompts) == 1:
            yield ("text", '<tool_call>{"name":"read","arguments":{"path":"probe.txt"}}</tool_call>')
        else:
            yield ("text", "File read.")
        yield ("done", "end_turn")

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", fake_stream)
    tool = {"type": "function", "function": {"name": "read", "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}
    first = client.post("/v1/chat/completions", json={"model": "router", "messages": [
        {"role": "user", "content": "Read probe.txt"}], "tools": [tool]})
    assert first.status_code == 200
    choice = first.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    call = choice["message"]["tool_calls"][0]
    assert json.loads(call["function"]["arguments"]) == {"path": "probe.txt"}
    second = client.post("/v1/chat/completions", json={"model": "router", "messages": [
        {"role": "user", "content": "Read probe.txt"}, choice["message"],
        {"role": "tool", "tool_call_id": call["id"], "content": "file data"}]})
    assert second.status_code == 200
    assert second.json()["choices"][0]["message"]["content"] == "File read."
    assert "file data" in prompts[1]


def test_enabled_invalid_tool_request_never_starts_agent(client, monkeypatch):
    """Unsupported definitions fail before a prompt is sent."""
    client.app.state.config.gateway.client_tools = True

    async def unexpected(*args, **kwargs):
        raise AssertionError("Runner must not be called")
        yield

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", unexpected)
    response = client.post("/v1/chat/completions", json={"model": "router", "messages": [
        {"role": "user", "content": "hello"}], "tools": [{"type": "function", "function": {
            "name": "read", "parameters": {"type": "object", "$ref": "https://example.com"}}}]})
    assert response.status_code == 400


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("text,stop", [
    ('<tool_call>{"name":"missing","arguments":{}}</tool_call>', "end_turn"),
    ('<tool_call>{"name":"read","arguments":{}}</tool_call>', "max_tokens"),
    ("x" * (256 * 1024 + 1), "end_turn"),
])
def test_enabled_invalid_agent_output_is_rejected(client, monkeypatch, text, stop, stream):
    """Malformed, interrupted, or oversized responses do not produce tool calls."""
    client.app.state.config.gateway.client_tools = True

    async def fake_stream(*args, **kwargs):
        yield ("text", text)
        yield ("done", stop)

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", fake_stream)
    response = client.post("/v1/chat/completions", json={"model": "router", "stream": stream, "messages": [
        {"role": "user", "content": "hello"}], "tools": [{"type": "function", "function": {
            "name": "read", "parameters": {"type": "object"}}}]})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "tool_bridge_invalid_response"


def test_enabled_streaming_rejects_unknown_options(client):
    """Unknown streaming options fail before starting an agent turn."""
    client.app.state.config.gateway.client_tools = True
    response = client.post("/v1/chat/completions", json={"model": "router", "stream": True,
        "messages": [{"role": "user", "content": "hello"}], "tools": [],
        "stream_options": {"unknown": True}})
    assert response.status_code == 400


def test_enabled_streaming_tool_call_includes_usage(client, monkeypatch):
    """A validated client tool call is returned as SSE with a usage event."""
    client.app.state.config.gateway.client_tools = True

    async def stream(*args, **kwargs):
        yield ("text", '<tool_call>{"name":"read","arguments":{"path":"probe.txt"}}</tool_call>')
        yield ("done", "end_turn")

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", stream)
    response = client.post("/v1/chat/completions", json={
        "model": "my-agent", "messages": [{"role": "user", "content": "Read probe.txt"}],
        "stream": True, "stream_options": {"include_usage": True},
        "tools": [{"type": "function", "function": {"name": "read", "parameters": {
            "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}],
    })
    assert response.status_code == 200
    chunks = _parse_sse_chat_chunks(response)
    calls = [c["choices"][0]["delta"]["tool_calls"] for c in chunks
             if c.get("choices") and "tool_calls" in c["choices"][0]["delta"]]
    assert calls[0][0]["function"]["name"] == "read"
    assert any(c.get("choices") and c["choices"][0].get("finish_reason") == "tool_calls" for c in chunks)
    assert any(c.get("choices") == [] and c.get("usage") is not None for c in chunks)
    assert "data: [DONE]" in response.text


@pytest.mark.asyncio
async def test_tool_stream_disconnect_cancels_buffered_turn(app):
    """A disconnect while buffering closes the agent stream promptly."""
    app.state.config.gateway.client_tools = True
    started = asyncio.Event()
    closed = asyncio.Event()

    async def stream(*args, **kwargs):
        try:
            started.set()
            await asyncio.Event().wait()
            yield ("done", "end_turn")
        finally:
            closed.set()

    app.state.runner = SimpleNamespace(run_turn_stream=stream)
    events = asyncio.Queue()
    payload = json.dumps({"model": "router", "stream": True, "tools": [],
                          "messages": [{"role": "user", "content": "hello"}]}).encode()
    await events.put({"type": "http.request", "body": payload, "more_body": False})

    async def receive():
        return await events.get()

    async def send(message):
        pass

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": "/v1/chat/completions",
             "raw_path": b"/v1/chat/completions", "query_string": b"",
             "headers": [(b"content-type", b"application/json")], "client": ("127.0.0.1", 1),
             "server": ("test", 80), "root_path": ""}
    task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(started.wait(), 2)
        await events.put({"type": "http.disconnect"})
        await asyncio.wait_for(closed.wait(), 1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_router_model_only_exposes_configured_alias_and_rejects_effort(app, tmp_path):
    """A mode-only router accepts its public alias and rejects an unavailable effort."""
    runner, trace = _make_runner(tmp_path, router_model="bob-auto", mode="ask")
    await runner.start()
    app.state.runner = runner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            listed = await client.get("/v1/models")
            assert listed.status_code == 200
            assert [item["id"] for item in listed.json()["data"]] == ["bob-auto"]
            response = await client.post("/v1/responses", json={"model": "bob-auto", "input": "hello"})
            assert response.status_code == 200
            assert response.json()["model"] == "bob-auto"
            response = await client.post("/v1/responses", json={
                "model": "bob-auto", "input": "hello", "reasoning": {"effort": "high"},
            })
            assert response.status_code == 400
            assert response.json()["error"]["code"] == "invalid_effort"
        methods = [item.get("method") for item in _read_trace(trace)]
        assert methods.count("session/prompt") == 1
        assert "session/set_mode" in methods
        assert "session/set_config_option" not in methods
    finally:
        await runner.stop()


@pytest.mark.parametrize("endpoint,stream", [("chat", False), ("chat", True), ("responses", False)])
@pytest.mark.asyncio
async def test_http_model_and_effort_reach_agent(app, tmp_path, endpoint, stream):
    """Advertised model and effort are selected before a successful HTTP turn."""
    runner, trace = _make_runner(tmp_path, "capabilities")
    await runner.start()
    app.state.runner = runner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            models = await client.get("/v1/models")
            assert "model-a" in [item["id"] for item in models.json()["data"]]
            if endpoint == "chat":
                response = await client.post("/v1/chat/completions", json={
                    "model": "model-a", "reasoning_effort": "high", "stream": stream,
                    "messages": [{"role": "user", "content": "hello"}],
                })
            else:
                response = await client.post("/v1/responses", json={
                    "model": "model-a", "reasoning": {"effort": "high"}, "input": "hello",
                })
        assert response.status_code == 200
        if stream:
            assert "data: [DONE]" in response.text
        else:
            assert response.json()["model"] == "model-a"
        requests = [message for message in _read_trace(trace) if message.get("method")]
        selections = [message["params"] for message in requests if message["method"] == "session/set_config_option"]
        assert [(item["configId"], item["value"]) for item in selections] == [
            ("model-key", "model-a"), ("effort-key", "high")]
        assert requests[-1]["method"] == "session/prompt"
    finally:
        await runner.stop()


@pytest.mark.asyncio
async def test_unavailable_configured_effort_is_gateway_error(app, tmp_path):
    """An invalid operator default is not blamed on the client."""
    runner, trace = _make_runner(tmp_path, router_model="router", default_effort="high")
    await runner.start()
    app.state.runner = runner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/v1/chat/completions", json={
                "model": "router", "messages": [{"role": "user", "content": "hello"}],
            })
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "acp_invalid_default_effort"
        assert not any(message.get("method") == "session/prompt" for message in _read_trace(trace))
    finally:
        await runner.stop()


@pytest.mark.parametrize("endpoint,stream", [("chat", False), ("chat", True), ("responses", False)])
@pytest.mark.asyncio
async def test_removed_model_is_rejected_before_prompt(app, tmp_path, endpoint, stream):
    """A previously advertised model is revalidated against the next ACP session."""
    runner, trace = _make_runner(tmp_path, "stale_model")
    await runner.start()
    app.state.runner = runner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            models = await client.get("/v1/models")
            assert [item["id"] for item in models.json()["data"]] == ["model-a"]
            if endpoint == "chat":
                response = await client.post("/v1/chat/completions", json={
                    "model": "model-a", "messages": [{"role": "user", "content": "hello"}], "stream": stream,
                })
            else:
                response = await client.post("/v1/responses", json={"model": "model-a", "input": "hello"})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_model"
        assert not any(message.get("method") == "session/prompt" for message in _read_trace(trace))
    finally:
        await runner.stop()


def test_chat_rejects_legacy_metadata_model(client):
    """The legacy prompt hint cannot contradict the selected OpenAI model."""
    response = client.post("/v1/chat/completions", json={"model": "model-a", "metadata": {"model": "other"},
                           "messages": [{"role": "user", "content": "hello"}]})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"


@pytest.mark.parametrize("part", [
    {"type": "image_url", "image_url": {"url": "https://example.invalid/image.png"}},
    {"type": "input_audio", "input_audio": {"data": "ignored"}},
    {"type": "text"},
])
@pytest.mark.parametrize("stream", [False, True])
def test_chat_rejects_non_text_content_parts(client, monkeypatch, part, stream):
    """The text-only chat contract rejects unsupported parts before prompting."""
    called = False

    async def run(**kwargs):
        nonlocal called
        called = True
        return ("unexpected", "end_turn", [])

    async def run_stream(**kwargs):
        nonlocal called
        called = True
        yield ("done", "end_turn")

    monkeypatch.setattr(client.app.state.runner, "run_turn", run)
    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", run_stream)
    response = client.post("/v1/chat/completions", json={
        "model": "model-a",
        "messages": [{"role": "user", "content": [{"type": "text", "text": "hello"}, part]}],
        "stream": stream,
    })

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert not called


@pytest.mark.parametrize("parameters", [
    {"max_tokens": 4},
    {"temperature": 0.2},
    {"top_p": 0.9},
    {"tools": []},
])
def test_chat_rejects_unsupported_parameters(client, monkeypatch, parameters):
    """Unsupported chat parameters fail as OpenAI-shaped errors instead of being ignored."""
    called = False

    async def run(**kwargs):
        nonlocal called
        called = True
        return ("unexpected", "end_turn", [])

    monkeypatch.setattr(client.app.state.runner, "run_turn", run)
    response = client.post("/v1/chat/completions", json={
        "model": "model-a", "messages": [{"role": "user", "content": "hello"}], **parameters,
    })

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_input"
    assert not called


@pytest.mark.asyncio
async def test_capabilities_endpoint_exposes_fresh_agent_options(app, tmp_path):
    """The management endpoint returns live model and mode capabilities."""
    from acpbox.routes import agent_config

    runner, _ = _make_runner(tmp_path, "capabilities")
    await runner.start()
    app.state.runner = runner
    app.include_router(agent_config.router)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/v1/agent/capabilities")
        assert response.status_code == 200
        assert response.json()["model"]["current"] == "model-b"
        assert response.json()["mode"]["source"] == "legacy_modes"
    finally:
        await runner.stop()


def test_chat_passes_openai_model_and_effort_to_runner(client, monkeypatch):
    """OpenAI model and reasoning effort are distinct ACP selection inputs."""
    seen = {}

    async def run(**kwargs):
        seen.update(kwargs)
        return ("ok", "end_turn", [])

    monkeypatch.setattr(client.app.state.runner, "run_turn", run)
    response = client.post("/v1/chat/completions", json={"model": "model-a", "reasoning_effort": "high",
                           "messages": [{"role": "user", "content": "hello"}]})
    assert response.status_code == 200
    assert seen["model_id"] == "model-a"
    assert seen["effort"] == "high"


@pytest.mark.asyncio
async def test_stream_disconnect_releases_runner_for_next_http_request(app, tmp_path):
    """An ASGI client disconnect closes the interrupted turn and releases the worker."""
    runner, _ = _make_runner(tmp_path, "stream_delay", router_model="router")
    await runner.start()
    app.state.runner = runner
    original_process = runner._proc
    events = asyncio.Queue()
    body = json.dumps({"model": "router", "messages": [{"role": "user", "content": "hello"}], "stream": True})
    await events.put({"type": "http.request", "body": body.encode(), "more_body": False})
    sent = []

    async def receive():
        return await events.get()

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.body" and b"reply session-1" in message.get("body", b""):
            await events.put({"type": "http.disconnect"})

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
        "query_string": b"", "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 12345), "server": ("test", 80), "root_path": "",
    }
    try:
        await asyncio.wait_for(app(scope, receive, send), 5)
        assert any(m["type"] == "http.response.start" and m["status"] == 200 for m in sent)
        assert original_process.returncode is not None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await asyncio.wait_for(client.get("/v1/models"), 5)
        assert response.status_code == 200
        assert [model["id"] for model in response.json()["data"]] == ["router"]
        assert runner._proc is not original_process
    finally:
        await runner.stop()


def test_chat_completion_ok(client):
    """POST /v1/chat/completions returns OpenAI format from mocked ACP."""
    r = client.post(
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [{"role": "user", "content": "Hello"}],
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["object"] == "chat.completion"
    assert data["model"] == "my-agent"
    assert len(data["choices"]) == 1
    assert data["choices"][0]["message"]["role"] == "assistant"
    assert data["choices"][0]["message"]["content"] == "Reply"
    assert data["choices"][0]["finish_reason"] == "stop"
    assert "usage" in data


def _parse_sse_chat_chunks(response) -> list[dict]:
    """Collect JSON objects from text/event-stream lines (excluding [DONE])."""
    chunks: list[dict] = []
    for line in response.iter_lines():
        if not line:
            continue
        text = line.decode("utf-8") if isinstance(line, (bytes, bytearray)) else line
        if not text.startswith("data: "):
            continue
        payload = text[len("data: ") :].strip()
        if payload == "[DONE]":
            continue
        chunks.append(json.loads(payload))
    return chunks


def test_chat_completion_stream_sse_and_content(client):
    """POST /v1/chat/completions with stream=true returns SSE chunks and full assistant text."""
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": True,
        },
    ) as r:
        assert r.status_code == 200
        assert "text/event-stream" in (r.headers.get("content-type") or "").lower()
        parts = _parse_sse_chat_chunks(r)
        assert len(parts) >= 2
        assert all(p.get("object") == "chat.completion.chunk" for p in parts)
        assert parts[0]["choices"][0]["delta"].get("role") == "assistant"
        assembled = "".join(
            (c["choices"][0]["delta"].get("content") or "")
            for c in parts
            if c["choices"][0].get("finish_reason") is None
        )
        assert assembled == "Reply"
        final = [c for c in parts if c["choices"][0].get("finish_reason") is not None]
        assert len(final) == 1
        assert final[0]["choices"][0]["finish_reason"] == "stop"


def test_chat_completion_stream_multipart_text(client, monkeypatch):
    """Stream merges multiple text parts from run_turn_stream."""

    async def _mock_stream(*args, **kwargs):
        yield ("text", "Hel")
        yield ("text", "lo")
        yield ("done", "end_turn")

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", _mock_stream)
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": True,
        },
    ) as r:
        assert r.status_code == 200
        parts = _parse_sse_chat_chunks(r)
        assembled = "".join(
            (c["choices"][0]["delta"].get("content") or "")
            for c in parts
            if c["choices"][0].get("finish_reason") is None
        )
        assert assembled == "Hello"


def test_chat_completion_stream_acp_session_updates(client, monkeypatch):
    """Streaming chunks may include acp.sessionId and acp.update (e.g. tool_call) from ACP."""

    async def _mock_stream(*args, **kwargs):
        yield (
            "session",
            {
                "sessionId": "sess-1",
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc_1",
                    "title": "run shell",
                    "status": "in_progress",
                },
            },
        )
        yield ("text", "Done.")
        yield ("done", "end_turn")

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", _mock_stream)
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": True,
        },
    ) as r:
        assert r.status_code == 200
        parts = _parse_sse_chat_chunks(r)
        acp_parts = [p for p in parts if "acp" in p]
        assert len(acp_parts) == 1
        assert acp_parts[0]["acp"]["sessionId"] == "sess-1"
        assert acp_parts[0]["acp"]["update"]["sessionUpdate"] == "tool_call"
        assert acp_parts[0]["acp"]["update"]["toolCallId"] == "tc_1"
        assembled = "".join(
            (c["choices"][0]["delta"].get("content") or "")
            for c in parts
            if c["choices"][0].get("finish_reason") is None
        )
        assert assembled == "Done."


def test_chat_completion_stream_acp_error(client, monkeypatch):
    """When run_turn_stream fails before producing data, the response is an error status."""

    async def _mock_err(*args, **kwargs):
        raise AcpStdioError("boom")
        yield  # pragma: no cover

    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", _mock_err)
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": True,
        },
    ) as r:
        assert r.status_code == 503
        body = r.read().decode("utf-8")
        assert "boom" in body


def test_chat_completion_empty_messages(client):
    """POST /v1/chat/completions with empty messages returns 400."""
    r = client.post(
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [],
        },
    )
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_input"


def test_chat_completion_acp_error(client, monkeypatch):
    """POST /v1/chat/completions when runner.run_turn raises maps to 503."""
    async def _mock_err(*args, **kwargs):
        raise AcpStdioError("Invalid input")
    monkeypatch.setattr(client.app.state.runner, "run_turn", _mock_err)
    r = client.post(
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )
    assert r.status_code == 503
    assert r.json()["error"]["message"] == "Invalid input"


@pytest.mark.parametrize("stream", [False, True])
def test_chat_authentication_error_has_openai_shape(client, monkeypatch, stream):
    """Authentication diagnostics are returned as a stable OpenAI-shaped error."""
    async def fail(*args, **kwargs):
        raise AcpStdioError("ACP agent authentication required", "acp_auth_required")

    async def fail_stream(*args, **kwargs):
        raise AcpStdioError("ACP agent authentication required", "acp_auth_required")
        yield

    monkeypatch.setattr(client.app.state.runner, "run_turn", fail)
    monkeypatch.setattr(client.app.state.runner, "run_turn_stream", fail_stream)
    response = client.post("/v1/chat/completions", json={
        "model": "ask", "messages": [{"role": "user", "content": "hello"}], "stream": stream,
    })
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "acp_auth_required"


def test_chat_completion_multiple_text_parts(client, monkeypatch):
    """POST /v1/chat/completions returns text from mock run_turn."""
    async def _mock(*args, **kwargs):
        return ("Hello world", "end_turn", [])
    monkeypatch.setattr(client.app.state.runner, "run_turn", _mock)
    r = client.post(
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [{"role": "user", "content": "Hi"}],
        },
    )
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "Hello world"


def test_chat_completion_non_stream_includes_acp_trace(client, monkeypatch):
    """POST /v1/chat/completions with stream=false includes acp.steps (summarized trace)."""

    async def _mock(*args, **kwargs):
        return (
            "Done.",
            "end_turn",
            [
                {"sessionId": "s1", "update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "think"}}},
                {
                    "sessionId": "s1",
                    "update": {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "bash", "kind": "execute"},
                },
                {
                    "sessionId": "s1",
                    "update": {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "t1",
                        "status": "completed",
                        "rawInput": {"command": "true", "description": "noop"},
                        "rawOutput": {"output": "", "metadata": {"exit": 0}},
                    },
                },
            ],
        )

    monkeypatch.setattr(client.app.state.runner, "run_turn", _mock)
    r = client.post(
        "/v1/chat/completions",
        json={
            "model": "my-agent",
            "messages": [{"role": "user", "content": "Hi"}],
            "stream": False,
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["choices"][0]["message"]["content"] == "Done."
    steps = data["acp"]["steps"]
    assert steps[0] == {"type": "reasoning", "text": "think"}
    assert steps[1]["type"] == "command"
    assert steps[1]["tool_call_id"] == "t1"
    assert steps[1]["command"] == "true"
    assert steps[1]["status"] == "completed"
    assert steps[1]["exit_code"] == 0
