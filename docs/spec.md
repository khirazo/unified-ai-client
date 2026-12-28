# Legacy ACPBox gateway specification

This specification describes the deprecated gateway retained during retirement. It does not define the active `unified_ai_client` library. See the [library quickstart](library-quickstart.md) for the library API and the independent [LLM via ACP repository](https://github.com/khirazo/llm-via-acp) for the maintained gateway product.

## Purpose

This project is an **ACP (Agent Client Protocol) Gateway**: it exposes an OpenAI-compatible HTTP API and translates requests to the [Agent Client Protocol](https://agentclientprotocol.com) over **stdio**. Clients (IDEs, scripts, OpenAI SDKs) call the gateway as if it were an OpenAI API; the gateway runs ACP-compatible agents as subprocesses and speaks JSON-RPC with them over stdin/stdout.

The gateway uses the Python SDK `agent-client-protocol` for ACP schema models and helpers. Content blocks for `session/prompt` are built via SDK helpers (for example `acp.text_block`) and validated against `acp.schema` from the pinned SDK version. Later ACP and SDK releases require separate compatibility validation.

Chat and Responses cancel pending ACP work when the client disconnects. A queued request does not interrupt the active turn; an interrupted active turn triggers agent process recovery. Completed agent actions cannot be rolled back.

## Agent Client Protocol (ACP)

ACP is a standard for communication between AI agents and clients. Key facts:

- **Transport**: The protocol uses **stdio** (standard input/output). The client launches the agent as a subprocess; messages are JSON-RPC 2.0, UTF-8, newline-delimited. There is no HTTP in the base ACP transport (streamable HTTP is a draft).
- **Flow**: Client sends `initialize` -> Agent responds with capabilities and `agentInfo` -> Client sends `session/new` (JSON field `cwd`, MCP servers) -> Agent returns `sessionId` -> Client sends `session/prompt` (sessionId, prompt content blocks) -> Agent streams `session/update` notifications and finally responds to `session/prompt` with `stopReason`. The gateway sets `cwd` from config **`workspace`** (env **`ACPBOX_ACP_WORKSPACE`**), default `./.acp-workspace`.
- **References**: See [upstream specification references](upstream-specifications.md) for the pinned Agent Client Protocol and OpenAI OpenAPI sources.

## Gateway Architecture

- **ACP process pool per uvicorn worker**: FastAPI lifespan starts `acp.processes` persistent subprocesses per worker (default 1, range 1–8). Each request borrows one process for its ACP session; processes can run concurrently. Total processes are `gateway.workers * acp.processes`. ACP uses stdio only (JSON-RPC).
- **Startup discovery**: By default each worker creates a session to log a bounded options snapshot before readiness. This is best effort and can be disabled with `acp.log_startup_options`; see [ACP lifecycle](acp-lifecycle.md).
- **Workspace**: `acp.workspace` / **`ACPBOX_ACP_WORKSPACE`** is resolved relative to the gateway process working directory and sent as the ACP `session/new` **`cwd`**. Default: `./.acp-workspace` (repo dir `.acp-workspace/` with a `.gitignore` that ignores all files except itself). The directory must exist before startup.
- **Permission requests**: `acp.permission_policy` defaults to `deny`; `allow_once` automatically selects an agent-offered one-time approval. This is separate from native agent configuration.
- **Authentication errors**: the SDK-defined authentication-required error is reported as `acp_auth_required` without exposing agent-provided error details. Initialization failure prevents startup; subsequent discovery failure is best effort.
- **Models list**: `GET /v1/models` reads the agent's model selector or an explicitly configured router model ID. ACP mode is configured separately. On agent failure, the gateway returns 503.
- **Initial text contract**: Chat Completions and Responses accept text input and return text output. Unsupported content types, known unsupported parameters, unknown top-level request fields, and invalid request shapes return HTTP 400 with an OpenAI-shaped `invalid_input` error. Chat Completions supports SSE; Responses does not.
- **Experimental client tools**: enabled by default, Chat can return one validated, prompt-mediated client function call as JSON or SSE; the HTTP client executes it and returns the result. The bridge can be disabled with `gateway.client_tools: false`. Responses tools are not supported. See [API mapping](api-mapping.md) for limits.
- **Dependencies**: The app is served with **uvicorn** (in `requirements.txt`). Windows multi-worker startup remains unresolved in the tested configuration; use one worker and the ACP pool for concurrency.

## API Mapping (summary)

| OpenAI endpoint | Gateway behavior |
|-----------------|------------------|
| `GET /v1/models` | Use worker's ACP process to discover model options or the configured router ID. 503 if agent fails. |
| `GET /v1/models/{id}` | Same; return one model if advertised; else 404. |
| `POST /v1/chat/completions` | Use worker's ACP process: session/new -> optional session/set_mode -> session/prompt -> aggregate agent text from session/update -> return OpenAI chat completion with optional JSON **`acp.steps`** (summarized reasoning + commands when `stream: false`), or **SSE** when `stream: true` (raw **`acp`** per chunk; terminal `data: [DONE]`). |
| `POST /v1/responses` | Same as above; optional `chat_id` for client continuity; optional **`acp.steps`** like chat non-stream. |
| `GET /v1/agent/capabilities` | Discover ACP mode, model and effort options. |
| `DELETE /v1/responses/{id}`, `DELETE /v1/sessions/{id}` | Gateway-only session store; no ACP call. |

## Conventions

- Comments in code are in English.
- Specs and user-facing docs may be in any language as needed.

## Client tool path guard

The `gateway.reject_agent_workspace_tool_paths` setting rejects newly generated Chat client tool calls that contain absolute paths within the agent workspace, with HTTP 502 `tool_bridge_agent_workspace_path`. It is enabled by default and can be disabled for configurations where it rejects legitimate paths; matching and limitations are described in [API mapping](api-mapping.md).
