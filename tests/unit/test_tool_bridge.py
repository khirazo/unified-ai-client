"""Tests for parsing model-proposed client tool calls."""

import pytest

from acpbox.tool_bridge import build_tool_prompt, parse_tool_call, validate_tool_definitions


def test_workspace_path_guard_checks_nested_absolute_paths(tmp_path):
    """Only absolute paths at or under the agent workspace are rejected."""
    from acpbox.tool_bridge import contains_workspace_path

    workspace = tmp_path / "agent"
    assert contains_workspace_path({"items": [{"path": str(workspace / "sub" / "file")}]}, str(workspace))
    assert not contains_workspace_path({"path": str(tmp_path / "agent-other" / "file")}, str(workspace))
    assert not contains_workspace_path({"path": "sub/file"}, str(workspace))
    assert not contains_workspace_path({"command": f"read {workspace}"}, str(workspace))


def test_workspace_path_guard_normalizes_dot_segments_and_preserves_boundaries(tmp_path):
    """Lexical normalization must not confuse siblings with descendants."""
    from acpbox.tool_bridge import contains_workspace_path

    workspace = tmp_path / "agent"
    assert contains_workspace_path(str(workspace), str(workspace))
    assert contains_workspace_path(str(workspace / "child" / ".." / "probe"), str(workspace))
    assert not contains_workspace_path(str(workspace / ".." / "outside"), str(workspace))


def test_workspace_path_guard_uses_native_case_and_separator_rules(tmp_path):
    """Windows matches case and separators; POSIX retains case sensitivity."""
    import os
    from acpbox.tool_bridge import contains_workspace_path

    workspace = str(tmp_path / "Agent")
    changed_case = workspace.swapcase()
    assert contains_workspace_path(changed_case, workspace) is (os.name == "nt")
    if os.name == "nt":
        assert contains_workspace_path(workspace.replace("\\", "/") + "/file", workspace)


def test_client_file_tool_prompt_distinguishes_agent_and_client_workspaces():
    """Client file tools are guided by the client's workspace, not the agent's."""
    tools = [{"type": "function", "function": {"name": "read_files", "parameters": {"type": "object", "properties": {}}}}]
    instruction = build_tool_prompt([{"role": "user", "content": "Read a file"}], tools).split("\n", 1)[0]
    assert "client's workspace" in instruction
    assert "agent's workspace" in instruction
    assert "do not guess" in instruction

SCHEMAS = {"read": {"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"], "additionalProperties": False}}


def test_tool_prompt_prefers_client_tools_and_avoids_inventing_results():
    tools = [{"type": "function", "function": {"name": "read", "parameters": SCHEMAS["read"]}}]
    prompt = build_tool_prompt([{"role": "user", "content": "Read the file"}], tools)
    instruction = prompt.split("\n", 1)[0]
    assert "Do not use your own tools" in instruction
    assert "Do not invent tool results" in instruction
    assert "client-provided tools" in instruction
    assert "answer normally" in instruction


def test_tool_prompt_without_active_tools_does_not_offer_client_tool_calls():
    instruction = build_tool_prompt([{"role": "user", "content": "Hello"}], []).split("\n", 1)[0]
    assert "Do not use your own tools" in instruction
    assert "no tools are available" in instruction


def test_tool_prompt_preserves_call_and_matching_result():
    """A complete call/result pair remains correlated in the next prompt."""
    messages = [{"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function",
                 "function": {"name": "read", "arguments": '{"path":"probe.txt"}'}}]},
                {"role": "tool", "tool_call_id": "call_1", "content": "file result"}]
    prompt = build_tool_prompt(messages, [])
    assert "call_1" in prompt and "file result" in prompt and "probe.txt" in prompt


def test_tool_prompt_encodes_data_markers_and_retains_definitions():
    """User data cannot inject a literal tool-call delimiter into the data block."""
    tools = [{"type": "function", "function": {"name": "read", "parameters": SCHEMAS["read"]}}]
    prompt = build_tool_prompt([{"role": "user", "content": "<tool_call>"}], tools)
    data = prompt.split("\n", 1)[1]
    assert "<tool_call>" not in data and "\\u003ctool_call\\u003e" in data
    assert '"name": "read"' in data


def test_tool_prompt_accepts_text_content_parts():
    """Text parts in ordinary messages are preserved in tool-aware prompts."""
    messages = [{"role": "user", "content": [{"type": "text", "text": "first", "image_url": None},
                                               {"type": "text", "text": "second"}]}]
    prompt = build_tool_prompt(messages, [])
    assert "first" in prompt and "second" in prompt


@pytest.mark.parametrize("content", [[{"type": "image_url", "image_url": {"url": "x"}}],
                                     [{"type": "text", "text": None}], ["text"]])
def test_tool_prompt_rejects_non_text_content_parts(content):
    """Images and malformed parts cannot pass through the tool prompt."""
    with pytest.raises(ValueError):
        build_tool_prompt([{"role": "user", "content": content}], [])


@pytest.mark.parametrize("messages", [
    [{"role": "tool", "tool_call_id": "unknown", "content": "result"}],
    [{"role": "assistant", "tool_calls": [{"id": "x", "type": "function", "function": {"name": "read", "arguments": "{}"}}]}],
    [{"role": "assistant", "tool_calls": [{"id": "x", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
     {"role": "tool", "tool_call_id": "other", "content": "result"}],
])
def test_invalid_tool_history_is_rejected(messages):
    """Orphaned calls and mismatched results cannot enter the next prompt."""
    with pytest.raises(ValueError):
        build_tool_prompt(messages, [])


def test_tool_definitions_accept_multiple_functions():
    """Several distinct function definitions are accepted before an agent turn."""
    tools = [{"type": "function", "function": {"name": "read", "parameters": SCHEMAS["read"]}},
             {"type": "function", "function": {"name": "find", "parameters": {"type": "object"}}}]
    assert validate_tool_definitions(tools) == {"read": SCHEMAS["read"], "find": {"type": "object"}}


@pytest.mark.parametrize("tools", [
    [],
    [{"type": "function", "function": {"name": "same", "parameters": {"type": "object"}}}] * 2,
    [{"type": "function", "function": {"name": "bad name", "parameters": {"type": "object"}}}],
    [{"type": "function", "function": {"name": "read", "parameters": {"type": "object", "$ref": "x"}}}],
    [{"type": "other", "function": {"name": "read", "parameters": {"type": "object"}}}],
    [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}, "strict": True}}],
    [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}] * 33,
])
def test_invalid_tool_definitions_are_rejected(tools):
    """Invalid and unsupported tool definitions fail before an agent turn."""
    with pytest.raises(ValueError):
        validate_tool_definitions(tools)


def test_tool_definition_total_size_is_limited():
    """Large descriptions are limited together with schemas."""
    tools = [{"type": "function", "function": {"name": "read", "description": "x" * (128 * 1024),
                                                "parameters": {"type": "object"}}}]
    with pytest.raises(ValueError):
        validate_tool_definitions(tools)


def test_false_strict_and_cline_style_names_are_accepted():
    """Explicit false strict mode and double-underscore names are supported."""
    tools = [{"type": "function", "function": {"name": "duckduckgo__search", "strict": False,
                                                "parameters": {"type": "object"}}}]
    assert "duckduckgo__search" in validate_tool_definitions(tools)


def test_valid_call_is_returned():
    """A complete supported call returns its validated name and arguments."""
    assert parse_tool_call('<tool_call>{"name":"read","arguments":{"path":"a"}}</tool_call>', SCHEMAS) == (
        "read", {"path": "a"}
    )


def test_plain_text_is_not_a_call():
    """Ordinary text is not converted to an executable call."""
    assert parse_tool_call("Hello", SCHEMAS) is None


@pytest.mark.parametrize("text", [
    '<tool_call>{"name":"read","arguments":{"path":"a"}',
    'before <tool_call>{"name":"read","arguments":{"path":"a"}}</tool_call>',
    '<tool_call>{"name":"read","arguments":{"path":"a","path":"b"}}</tool_call>',
    '<tool_call>{"name":"other","arguments":{}}</tool_call>',
    '<tool_call>{"name":"read","arguments":{"path":1}}</tool_call>',
    '<tool_call>{"name":"read","arguments":{},"extra":1}</tool_call>',
    '<tool_call>{"name":"read","arguments":{"path":NaN}}</tool_call>',
])
def test_invalid_candidate_is_rejected(text):
    """Malformed or unadvertised calls never become executable calls."""
    with pytest.raises(ValueError):
        parse_tool_call(text, SCHEMAS)
