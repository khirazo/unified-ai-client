"""Tests for client tool request and response models."""

from acpbox.schemas import ChatCompletionChoice, CreateChatCompletionRequest


def test_chat_model_preserves_tool_request_and_history():
    """The request model retains tool definitions and call/result history."""
    body = CreateChatCompletionRequest.model_validate({
        "model": "router", "stream": True, "stream_options": {"include_usage": True},
        "tools": [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}],
        "tool_choice": "auto", "messages": [
            {"role": "assistant", "tool_calls": [{"id": "call_a", "type": "function",
                "function": {"name": "read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_a", "content": "done"},
        ],
    })
    assert body.messages[1].tool_call_id == "call_a"
    assert body.tools[0]["function"]["name"] == "read"
    assert body.stream_options == {"include_usage": True}


def test_chat_choice_can_represent_a_tool_call():
    """A completed function call has the tool_calls finish reason."""
    choice = ChatCompletionChoice.model_validate({"finish_reason": "tool_calls", "message": {
        "role": "assistant", "tool_calls": [{"id": "call_a", "type": "function",
        "function": {"name": "read", "arguments": "{}"}}]}})
    assert choice.message.tool_calls[0]["id"] == "call_a"
