"""Exercise the client tool bridge with the OpenAI SDK and a fake ACP agent."""

import json

import httpx
import pytest
from openai import AsyncOpenAI

from tests.unit.test_acp_stdio import _make_runner, _read_trace


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_sdk_tool_roundtrip_with_fake_agent(app, tmp_path, stream: bool) -> None:
    """The SDK reads a call and returns its result to a new ACP session."""
    app.state.config.gateway.client_tools = True
    runner, trace = _make_runner(tmp_path, "client_tools", router_model="router")
    await runner.start()
    app.state.runner = runner
    transport = httpx.ASGITransport(app=app)
    http_client = httpx.AsyncClient(transport=transport, base_url="http://test")
    sdk = AsyncOpenAI(api_key="test", base_url="http://test/v1", http_client=http_client)
    messages = [{"role": "user", "content": "Read probe.txt"}]
    tools = [{"type": "function", "function": {"name": "read", "parameters": {
        "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]
    try:
        if stream:
            response = await sdk.chat.completions.create(
                model="router", messages=messages, tools=tools, stream=True,
                stream_options={"include_usage": True},
            )
            chunks = [chunk async for chunk in response]
            call = next(chunk.choices[0].delta.tool_calls[0] for chunk in chunks
                        if chunk.choices and chunk.choices[0].delta.tool_calls)
            assert any(chunk.choices and chunk.choices[0].finish_reason == "tool_calls" for chunk in chunks)
            assert chunks[-1].usage.total_tokens == 0
        else:
            response = await sdk.chat.completions.create(model="router", messages=messages, tools=tools)
            assert response.choices[0].finish_reason == "tool_calls"
            call = response.choices[0].message.tool_calls[0]
        assert call.function.name == "read"
        assert json.loads(call.function.arguments) == {"path": "probe.txt"}
        messages.extend([
            {"role": "assistant", "content": None, "tool_calls": [{"id": call.id, "type": "function",
                "function": {"name": call.function.name, "arguments": call.function.arguments}}]},
            {"role": "tool", "tool_call_id": call.id, "content": "file data"},
        ])
        result = await sdk.chat.completions.create(model="router", messages=messages)
        assert result.choices[0].message.content == "File read."
        prompts = [item for item in _read_trace(trace) if item.get("method") == "session/prompt"]
        assert len(prompts) == 2
        assert "file data" in prompts[1]["params"]["prompt"][0]["text"]
        assert prompts[0]["params"]["sessionId"] != prompts[1]["params"]["sessionId"]
    finally:
        await sdk.close()
        await runner.stop()
