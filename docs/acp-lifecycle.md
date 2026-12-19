# ACP lifecycle

How the gateway talks to ACP agents over stdio (no HTTP). Each worker maintains a pool of persistent ACP processes.

## Process pool per worker

Each Uvicorn worker starts `acp.processes` agent subprocesses (default 1, range 1–8) and stores their pool in `app.state.runner`. A bare executable is resolved through the subprocess `PATH`; an explicit path is used unchanged. Startup fails and cleans up all attempted processes if any initialization fails. All processes share the configured command, workspace, environment and agent credentials. Total process count is workers multiplied by `acp.processes`; worker session records remain isolated.

After initialization, each worker normally creates one discovery session on an available process and logs a bounded snapshot of advertised mode, model and effort IDs without sending a prompt. A configured mode is applied in that session. Failed discovery is best effort: the affected runner discards an interrupted process and restarts it on its next request. Discovery waits up to 30 seconds plus cleanup before readiness. Set `acp.log_startup_options` to false to skip it. The snapshot need not match later sessions or other processes. Option IDs can be sensitive, and output filtering cannot guarantee secret removal.

For each turn, the gateway includes a common advisory instruction against using agent-native tools and encourages available client-provided tools when needed. Agent compliance is not guaranteed; ACP permission responses only cover permission requests the agent sends. The gateway does not claim that agent tools were blocked or that absent notifications prove no operation occurred.

On Windows, a two-worker CLI test with Python 3.14 and Uvicorn 0.55 failed before discovery because the selected event loop did not implement subprocess creation. Use one worker in that tested configuration; multi-worker startup on Windows remains unresolved and other versions have not been assessed.

ACP uses **stdio** only: the agent is launched as a subprocess and communication is JSON-RPC over stdin/stdout (newline-delimited). The gateway relies on the `agent-client-protocol` Python SDK for ACP schema models and helpers when constructing `session/prompt` content blocks, while the stdio transport remains a simple JSON-RPC loop in the gateway.

On Windows, each runner creates a separate kill-on-close Job Object. A small gateway-owned helper joins that job before it starts the configured agent, so agent descendants created through the normal Windows process-creation path are owned before they can outlive the runner. Closing the job on shutdown, cancellation, timeout, launch failure, or gateway process exit terminates its members. If job ownership cannot be established, startup fails with `acp_launch_error`; check any host job restrictions. This does not establish control of independently created or escaped processes, nor does it undo completed agent actions.

## Per-request flow

For each `POST /v1/chat/completions` or `POST /v1/responses` in that worker:

1. **Lease** – A request waits for an available runner and holds it until its response or stream is finished. Each runner also uses an asyncio lock because its stdio is a single stream.
2. **Initialize** – If not yet done, send JSON-RPC `initialize`; wait for result.
3. **Session** – Send `session/new` with `cwd` set to the configured **workspace** (`acp.workspace` / **`ACPBOX_ACP_WORKSPACE`**, default `./.acp-workspace`) and empty `mcpServers`; receive `sessionId`.
4. **Selection** – Apply the configured ACP mode and validate the request model and effort against that session.
5. **Prompt** – Send `session/prompt` with `sessionId` and prompt content blocks (from OpenAI messages). Read messages from stdout until the `session/prompt` response:
   - On `session/update` with `agent_message_chunk`: append text to the aggregated reply.
   - On `session/request_permission`: `deny` (the default) returns a cancelled outcome. `allow_once` selects an offered `allow_once` option by ID; if none is available, it returns cancelled. Both streaming and non-streaming turns use this policy.
6. **Result** – When the `session/prompt` response is received, use aggregated text and `stopReason`. The process stays alive for the next request.

In `pipe` mode, agent stderr is drained and discarded without forwarding its contents. The `stderr_pipe_split` setting has no effect in this mode. `inherit` still sends raw stderr directly to the gateway's stderr, so operators must protect those logs.

When a turn is cancelled, times out, or a response stream closes before completion, the gateway sends `session/cancel` when a session is known and stops the affected process. The next request starts a fresh process. A timeout is reported as an ACP gateway error; once an SSE response has started, its HTTP status cannot be changed.

Chat and Responses also cancel pending work on an HTTP disconnect before response headers are sent. A request cancelled while waiting does not consume a runner or interrupt active turns. Cancellation is best effort and cannot roll back agent actions already performed. Waiting requests have no separate queue limit or fairness guarantee.

Agent permission requests received while initializing or setting session options use the same configured permission policy as requests during a prompt. Other agent requests during these operations receive a JSON-RPC method-not-found response.

Permission decision logs identify the runner and the tracked Chat or Responses request whose lease was active when the decision was observed. Requests outside a tracked lease use `request_id=none`. A delayed agent message may originate from earlier work, and the decision is logged before its response is written; these identifiers do not prove causation or delivery.

Permission decision logs identify the runner and the tracked Chat or Responses request whose lease was active when the decision was observed. Requests outside a tracked lease use `request_id=none`. A delayed agent message may originate from earlier work, and the decision is logged before its response is written; these identifiers do not prove causation or delivery.

Agent requests and gateway requests have independent JSON-RPC ID namespaces. During prompts as well as setup, an incoming message with a method and ID is handled as an agent request even if its ID matches the outstanding gateway request.

During option selection, ACPBox tracks updates for the active session until the setter replies. The full configuration in the reply takes precedence. If the reply omits it, ACPBox can use a configuration update received before that reply. Before sending the prompt, ACPBox checks that later setters have preserved the selected mode and model.

Disconnect cleanup is shielded from the ASGI cancellation scope so the child process is reaped before the worker is released. Cancellation notification writes are bounded to one second.

Agent JSON-RPC error messages are not returned to clients. The gateway uses `acp_agent_error`, `acp_invalid_message`, `acp_eof`, `acp_timeout`, or `acp_launch_error` as applicable in its OpenAI-shaped error response.

Launch failures from either the per-worker runner or one-shot model discovery use `acp_launch_error`. The message identifies only the configured executable's basename and recommends checking the command and workspace; it omits full paths, additional command arguments, environment values, and raw operating-system exception details.

The pinned SDK defines JSON-RPC error code `-32000` as authentication required. ACPBox maps it to `acp_auth_required` with a generic instruction to complete the agent's provisioning procedure. It never includes the agent's error text or data. During initialization this error prevents startup; during the subsequent best-effort discovery it is logged and startup continues. License and workspace trust errors have no verified generic code and are not classified by text.

## Agent permissions

ACP permission requests are handled by the configured `acp.permission_policy`. Native agent configuration is managed separately by the operator; the gateway does not edit it.

## GET /v1/models

Borrows an available runner and creates a session to discover selectable model IDs or return an explicitly configured router alias. The result is a snapshot from that process, not a guarantee that all processes report identical capabilities. Each turn validates its selection against its own session. If discovery fails, the gateway returns an error.

## Shutdown

When the worker shuts down, the pool rejects waiting requests and stops every ACP process, terminating a process that does not exit within the configured wait. On Windows, closing each runner's Job Object also stops its owned descendants.
