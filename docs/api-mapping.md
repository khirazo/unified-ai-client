# API mapping

How each OpenAI-compatible endpoint is implemented using ACP over stdio.

Chat and Responses monitor client disconnects before returning a response. A disconnected request waiting for an available ACP process is cancelled without interrupting active turns. If its ACP turn has started, the gateway attempts cancellation and restarts the affected agent process before its next turn. Ordinary Chat SSE also monitors disconnects after streaming starts. Cancellation cannot undo agent actions that have already occurred.

Client-defined Chat tools are enabled by default through an experimental, prompt-mediated bridge that returns at most one validated call for the HTTP client to execute, in JSON or SSE. Set `gateway.client_tools: false` or `ACPBOX_GATEWAY_CLIENT_TOOLS=false` to disable it. Tool results must be sent back in the following request history. Only a limited JSON Schema subset and `auto` or `none` tool selection are supported; unsupported definitions and parallel calls are rejected. Responses tools remain unsupported. Model compliance, injection resistance, and compatibility with any specific agent or client are not guaranteed. Tool-enabled turns buffer the complete agent response before sending SSE and reject invalid or oversized output; generation is not displayed incrementally. When requested, the usage event reports zero placeholder counts, not measured tokens. The ACP agent's own tools and permission policy remain independent.

By default, `gateway.reject_agent_workspace_tool_paths: true` rejects a newly generated, validated tool call with HTTP 502 `tool_bridge_agent_workspace_path` if any JSON argument value is an absolute path to the agent workspace or its descendant. This applies before either JSON or buffered SSE starts. It does not inspect history, ordinary text, relative paths, commands containing embedded paths, URLs, links, aliases, other operating-system path formats, or agent-native tools. Matching is lexical on the gateway OS; no filesystem link resolution is performed for arguments. Existing shared-workspace configurations or remote clients using the same path string for a different location may see legitimate calls rejected. Operators can set the option to `false` after reviewing this trade-off. This guard is not an authorization boundary.

The supported schema keywords include the numeric bounds `minimum`, `maximum`, and `exclusiveMinimum`, which are enforced on generated arguments. Unsupported constraints are rejected.

When the agent returns the SDK-defined authentication-required error, requests receive a 503 OpenAI-shaped error with code `acp_auth_required` and a generic provisioning instruction. Agent-provided error text and data are not included. Authentication failure during initialization prevents startup; a failure in subsequent option discovery is best effort. Consult the gateway logs. Errors after SSE output has begun cannot change the HTTP status.

Startup option discovery is separate from request validation and is best effort. Its logged mode, model and effort choices are a single session snapshot and do not guarantee that a later request will succeed. A configured router alias is a logical gateway ID, not a discovered model.

Chat and Responses prompts include a common instruction asking the agent not to use its own tools or execution environment, to use available client-provided tools when needed, and not to invent tool results. For Chat client tools, `tool_choice: none` still removes client tools from the prompt and `auto` does not require a call. Responses does not support client-defined tools. This is an advisory prompt, not a security boundary or a guarantee that agent-native tools will not run; it can affect ordinary answers and interact with client and agent instructions. Agent-specific controls and independent isolation remain necessary where tool use must be restricted.

When Chat client tools are available, the prompt also asks the agent to use the client's workspace and instructions for client file-tool paths, not to assume its own ACP workspace is the client's, and to ask when the location is unclear. The gateway does not independently know or validate the client's workspace; this instruction does not enforce path selection. Clients must validate and approve tool arguments. The instruction may lead an agent to ask for clarification or change tool selection.

## Models and agent modes

The list of models comes from the ACP session's model configuration option, or an explicitly configured logical router model ID. Modes are separate from LLM models.

| OpenAI | Gateway | Notes |
|--------|---------|--------|
| `GET /v1/models` | Worker agent -> `session/new` | Returns advertised model IDs or the configured router ID. 503 if agent fails. |
| `GET /v1/models/{model}` | Same | Returns the model if advertised; otherwise 404. |

`GET /v1/agent/capabilities` creates a fresh session, applies the gateway-configured mode if present, and reports the resulting agent-advertised mode, model and effort options and current values. Chat uses `reasoning_effort`; Responses uses `reasoning.effort`. `reasoning.mode` is not supported. This replaces the earlier behavior where `model` selected an ACP mode.

Selections are checked against each turn's ACP session; an explicitly unavailable model or effort produces a 400 `invalid_model` or `invalid_effort` before prompting. If a configured default effort is unavailable, the gateway returns 503 `acp_invalid_default_effort` instead. Capability data is a snapshot and can differ between sessions.

The former `metadata.model` prompt hint is rejected with `invalid_input`; use the request's `model` field instead.

## Initial-tier capability matrix

| Capability | Chat Completions | Responses | Contract |
| --- | --- | --- | --- |
| Text input and output | Supported | Supported | Chat accepts strings or `text` parts; Responses accepts strings or `input_text` parts. Other content types, including images and audio, return HTTP 400 `invalid_input` before prompting. |
| Streaming | JSON or SSE | Not supported | Only Chat Completions honors `stream`. |
| Model and effort | `model`, `reasoning_effort` | `model`, `reasoning.effort` | Values are checked against the actual ACP session; unavailable explicit selections fail rather than falling back. |
| ACP mode | Gateway configuration | Gateway configuration | Configure `acp.mode`; mode is not an OpenAI model or per-request parameter. |
| Unsupported parameters | Rejected | Rejected | Known unsupported fields (`max_tokens`, `temperature`, `top_p`, and `instructions`) and unknown top-level fields return HTTP 400 `invalid_input`; `reasoning.mode` is also rejected. |
| Tools and permissions | Experimental client functions enabled by default, JSON or SSE | Agent-managed only | Client functions are executed by the HTTP client; agent-native tools are controlled by the agent and may appear in `acp` trace data. Permission policy defaults to `deny`. |
| Sessions | New ACP session per request | New ACP session per request | Responses `chat_id` groups gateway records only; it does not resume ACP conversation state. |
| MCP and subagents | Agent-dependent | Agent-dependent | The gateway does not pass client MCP servers or manage subagents; agent-native integrations remain controlled by the agent. |
| Agent capabilities | Discovery API | Discovery API | `/v1/agent/capabilities` reports agent-advertised options. |

Request-shape validation errors use HTTP 400 and the OpenAI error envelope with code `invalid_input`.

## Chat Completions (stateless)

| OpenAI | ACP (stdio) | Notes |
|--------|-------------|--------|
| `POST /v1/chat/completions` | Initialized pooled agent -> `session/new` -> option selection -> `session/prompt` | `session/new` **`cwd`** comes from **`ACPBOX_ACP_WORKSPACE`** / `acp.workspace` (default `./.acp-workspace`). `messages` -> ACP prompt content blocks. Reply from `session/update` agent_message_chunk -> assistant `content`. |

**Request mapping (messages -> ACP prompt):**

- Messages are converted to one or more ACP `ContentBlock` values from the python SDK. The gateway uses helpers from `agent-client-protocol` (for example `acp.text_block`) so the resulting JSON matches the official ACP schema.
- System/user/assistant messages are concatenated into a single text block of the form `\"role: content\"` separated by blank lines.

**Non-stream response:** Aggregated text from `session/update` (agent_message_chunk) becomes the assistant message. One choice, `finish_reason` from ACP `stopReason`. `usage` counts are zero placeholders, not measured token counts. The JSON body may include **`acp`**: `{ "steps": [ ... ] }` where each step is either `{ "type": "reasoning", "text": "<merged agent_thought_chunk text in order>" }` or `{ "type": "command", "tool_call_id", "title", "kind", "status", "command", "description", "output", "exit_code" }` (one row per tool, fields merged from `tool_call` / `tool_call_update`). Streaming noise such as `usage_update`, mode updates, and `plan` is omitted. Omitted or null when there are no steps.

**Streaming (`stream: true`):** Response `Content-Type: text/event-stream`. Each line is `data: ` + JSON object with `object: "chat.completion.chunk"`, same `id` for the request, then a terminal `data: [DONE]`. The gateway maps each ACP `agent_message_chunk` to a chunk with `choices[0].delta.content`. Additional ACP `session/update` kinds (`tool_call`, `tool_call_update`, `agent_thought_chunk`, `plan`, and other variants) are forwarded as separate chunk objects with an empty `choices[0].delta` and an **`acp`** object: `{ "sessionId", "update" }` where **`update`** is the ACP payload (includes **`sessionUpdate`**). Standard OpenAI clients can ignore **`acp`**; curl and custom UIs can show agent progress. The first text delta may be preceded by **`acp`**-only chunks. The first delta with assistant text may include `role: assistant` only; the last chunk has `choices[0].finish_reason` (ACP `end_turn` maps to `stop`). If `session/prompt` fails before the first chunk, the server returns **503** with the usual JSON error body (same as non-stream).

**Limitations:** `/v1/responses` does not support streaming. Only `/v1/chat/completions` honors `stream`.

## Responses and gateway records

| OpenAI | ACP (stdio) | Notes |
|--------|-------------|--------|
| `POST /v1/responses` | Same as chat (same workspace `cwd` for `session/new`) | Optional `chat_id` is stored and returned for client continuity; each HTTP request still opens a new ACP session on the same process. |
| `DELETE /v1/responses/{response_id}` | Gateway only | Removes response from session store; returns `{ id, object: "response", deleted: true }`. |
| `GET /v1/responses/{response_id}` | - | Not implemented (501). |
| `DELETE /v1/sessions/{chat_id}` | Gateway only | Extension: deletes all response_ids for that session. |

**Request mapping:** `input` (string or list of items) -> ACP prompt content blocks (same as chat).

**Response:** Same as chat: aggregated text -> `output[].content[].text`, plus `id`, `chat_id`, zero placeholder `usage` counts, and optional **`acp`** (same `steps` summary as chat non-stream).

## Agent capabilities

`GET /v1/agent/capabilities` reports ACP session capabilities. Native agent configuration is managed separately by the operator; the gateway does not edit it.

## Error format

- ACP stdio errors (e.g. from `AcpStdioError`) are mapped to 503 with OpenAI-style body.
- Validation errors (empty messages) -> 400.
- Response body is always OpenAI-style: `{ "error": { "code", "message", "type" } }`.
