# ACP lifecycle

How the gateway talks to the ACP agent over stdio (no HTTP). **One ACP process per uvicorn worker** (started in lifespan, reused for all requests in that worker).

## One process per worker

The API runs under **uvicorn**. Each worker process has its own FastAPI app and its own lifespan. In lifespan the gateway starts **one** ACP agent subprocess (`asyncio.create_subprocess_exec(*resolved_command, ...)`) and stores it in `app.state.runner`. A bare executable is resolved through the subprocess `PATH` before launch; an explicit path is used unchanged. With 8 workers you get 8 ACP binary instances. The process is not terminated after each request; it is reused for the next request in the same worker. On worker shutdown, the gateway calls `runner.stop()` to terminate the ACP process.

After initialization, each worker normally creates a discovery session and logs a bounded snapshot of advertised mode, model and effort IDs without sending a prompt. A configured mode is applied in that session. Failed discovery is best effort: the runner discards an interrupted process and restarts it on the next request. Discovery waits up to 30 seconds plus cleanup before readiness; several workers create several sessions. Set `acp.log_startup_options` to false to skip it. Session creation and mode selection can have agent-specific side effects, and the snapshot need not match later sessions. Option IDs can be sensitive, and output filtering cannot guarantee secret removal.

For each turn, the gateway includes a common advisory instruction against using agent-native tools and encourages available client-provided tools when needed. Agent compliance is not guaranteed; ACP permission responses only cover permission requests the agent sends. The gateway does not claim that agent tools were blocked or that absent notifications prove no operation occurred.

On Windows, a two-worker CLI test with Python 3.14 and Uvicorn 0.55 failed before discovery because the selected event loop did not implement subprocess creation. Use one worker in that tested configuration; multi-worker startup on Windows remains unresolved and other versions have not been assessed.

ACP uses **stdio** only: the agent is launched as a subprocess and communication is JSON-RPC over stdin/stdout (newline-delimited). The gateway relies on the `agent-client-protocol` Python SDK for ACP schema models and helpers when constructing `session/prompt` content blocks, while the stdio transport remains a simple JSON-RPC loop in the gateway.

## Per-request flow (same process)

For each `POST /v1/chat/completions` or `POST /v1/responses` in that worker:

1. **Lock** – The runner uses an asyncio lock so only one request at a time uses the process (stdio is single-stream).
2. **Initialize** – If not yet done, send JSON-RPC `initialize`; wait for result.
3. **Session** – Send `session/new` with `cwd` set to the configured **workspace** (`acp.workspace` / **`ACPBOX_ACP_WORKSPACE`**, default `./workspace`) and empty `mcpServers`; receive `sessionId`.
4. **Mode** – If the request has a `model` (mode id), send `session/set_mode` with that `modeId`.
5. **Prompt** – Send `session/prompt` with `sessionId` and prompt content blocks (from OpenAI messages). Read messages from stdout until the `session/prompt` response:
   - On `session/update` with `agent_message_chunk`: append text to the aggregated reply.
   - On `session/request_permission`: `deny` (the default) returns a cancelled outcome. `allow_once` selects an offered `allow_once` option by ID; if none is available, it returns cancelled. Both streaming and non-streaming turns use this policy.
6. **Result** – When the `session/prompt` response is received, use aggregated text and `stopReason`. The process stays alive for the next request.

In `pipe` mode, agent stderr is drained and discarded without forwarding its contents. The `stderr_pipe_split` setting has no effect in this mode. `inherit` still sends raw stderr directly to the gateway's stderr, so operators must protect those logs.

When a turn is cancelled, times out, or a response stream closes before completion, the gateway sends `session/cancel` when a session is known and stops the affected process. The next request starts a fresh process. A timeout is reported as an ACP gateway error; once an SSE response has started, its HTTP status cannot be changed.

Chat and Responses also cancel pending work on an HTTP disconnect before response headers are sent. If the request is still waiting for the worker lock, the current turn and its process are left alone. Cancellation is best effort and cannot roll back agent actions already performed.

Agent permission requests received while initializing or setting session options use the same configured permission policy as requests during a prompt. Other agent requests during these operations receive a JSON-RPC method-not-found response.

Agent requests and gateway requests have independent JSON-RPC ID namespaces. During prompts as well as setup, an incoming message with a method and ID is handled as an agent request even if its ID matches the outstanding gateway request.

During option selection, ACPBox tracks updates for the active session until the setter replies. The full configuration in the reply takes precedence. If the reply omits it, ACPBox can use a configuration update received before that reply. Before sending the prompt, ACPBox checks that later setters have preserved the selected mode and model.

Disconnect cleanup is shielded from the ASGI cancellation scope so the child process is reaped before the worker is released. Cancellation notification writes are bounded to one second.

Agent JSON-RPC error messages are not returned to clients. The gateway uses `acp_agent_error`, `acp_invalid_message`, `acp_eof`, `acp_timeout`, or `acp_launch_error` as applicable in its OpenAI-shaped error response.

Launch failures from either the per-worker runner or one-shot model discovery use `acp_launch_error`. The message identifies only the configured executable's basename and recommends checking the command and workspace; it omits full paths, additional command arguments, environment values, and raw operating-system exception details.

The pinned SDK defines JSON-RPC error code `-32000` as authentication required. ACPBox maps it to `acp_auth_required` with a generic instruction to complete the agent's provisioning procedure. It never includes the agent's error text or data. During initialization this error prevents startup; during the subsequent best-effort discovery it is logged and startup continues. License and workspace trust errors have no verified generic code and are not classified by text.

## Agent permissions

The gateway manages the agent's permissions through its native config file (e.g. `opencode.json` for OpenCode, `.claude/settings.json` for Claude). Changes made via `PUT/PATCH /v1/agent/permissions` are written to disk. Since each request creates a fresh ACP session (`session/new`), the agent re-reads its config and applies the updated permissions. This means permission changes take effect on the very next request without restarting the ACP process.

## GET /v1/models

Uses the worker's ACP process: `initialize` (if not yet done) and `session/new`, then reads **modes.availableModes** from the `session/new` result. The `id` of each mode (e.g. `plan`, `build` for OpenCode) is returned as an OpenAI model. If the agent does not report modes, the gateway uses the agent name from `initialize` or `"default"`. If the agent fails, the gateway returns 503.

## Shutdown

When the worker shuts down (e.g. uvicorn receives SIGTERM), the lifespan context exits and the gateway calls `runner.stop()`: it sends SIGTERM to the ACP process, then SIGKILL if it does not exit within a few seconds.
