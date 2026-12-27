# Unified AI Client

An embeddable asynchronous Python client for OpenAI-compatible APIs, Agent Client Protocol (ACP) agents, and Sign in with ChatGPT (SIWC).

The project is being extracted from the LLM via ACP gateway. New library development happens in the `unified_ai_client` package. The old `acpbox` gateway CLI is deprecated; use the independent `llm-via-acp` repository when you need the HTTP gateway.

The first implemented adapter supports text generation, streaming, and strict JSON Schema output through OpenAI-compatible Chat Completions endpoints. ACP and SIWC adapters are planned for the initial library release. Client-defined tool calls are not yet supported by the OpenAI-compatible adapter.

See the [library quickstart](docs/library-quickstart.md) for the new package API.

## Legacy ACPBox gateway

The remaining sections document the gateway inherited from the source repository. They describe the deprecated `acpbox` application while it is being retired and do not define the new library API.

OpenAI-compatible HTTP API that acts as a **gateway to the Agent Client Protocol (ACP)**. Clients use the usual OpenAI endpoints (`/v1/models`, `/v1/chat/completions`, `/v1/responses`); each **uvicorn** worker maintains a configurable pool of ACP processes over **stdio** (JSON-RPC).

> **Project status:** LLM via ACP is an independent, unofficial project derived from ACPBox. To preserve compatibility, its Python distribution name, `acpbox` CLI, Python module, API contract, and `ACPBOX_*` environment variables remain unchanged.

## Problem

Many tools and SDKs expect an OpenAI-style API. ACP agents (e.g. [OpenCode](https://github.com/sst/opencode) via `opencode acp`, or **Cursor Agent** via `agent acp`) speak the [Agent Client Protocol](https://agentclientprotocol.com) over stdin/stdout. This gateway provides a single HTTP entry point: one base URL and an OpenAI-shaped API.

An experimental client-tool bridge, enabled by default, supports Chat function calls with limited schemas in JSON and SSE responses. It relies on agent-generated text, so behavior and client compatibility are not guaranteed; see [API mapping](docs/api-mapping.md) for limitations.

## How it works

1. **Config** – YAML and env define the agent command, env vars, and **workspace** (`ACPBOX_ACP_WORKSPACE`, default `./.acp-workspace`) passed as ACP `session/new` `cwd`.
2. **ACP process pool** – Each worker starts `acp.processes` agent subprocesses (default 1) and keeps them for the worker's lifetime. ACP uses **stdio** only (JSON-RPC, newline-delimited).
3. **Reuse per request** – Each request borrows an available process for `session/new`, selection and `session/prompt`; separate processes can serve requests concurrently. The process is reused after the request.
4. **Translation** – OpenAI requests are converted to ACP JSON-RPC; ACP content (e.g. `session/update` agent_message_chunk) is converted back to OpenAI chat/responses format.
   - `GET /v1/models` – Discovers model selection options from a new agent session, or exposes an explicitly configured router model ID.
   - `POST /v1/chat/completions` – `model` selects an advertised LLM model or configured router ID; `reasoning_effort` selects an advertised effort. Agent mode is configured separately. Text-only input; supports JSON and SSE responses.
   - `POST /v1/responses` – Same; text-only input, non-streaming; optional `chat_id` for client-side continuity; **`acp.steps`** when present, like chat.
   - `GET /v1/agent/capabilities` – Discovers the agent's mode, model, and effort options.

See [docs/spec.md](docs/spec.md) and [upstream specification references](docs/upstream-specifications.md) for details.

If a Chat or Responses client disconnects, the gateway cancels its pending work; an interrupted active turn triggers agent process recovery. On Windows, the runner's isolated Job Object also terminates normally created agent descendants during recovery and shutdown. Cancellation cannot undo actions the agent has already performed.

```mermaid
sequenceDiagram
    participant Client
    participant Gateway
    participant AgentProcess

    Note over Gateway,AgentProcess: One initialized ACP process from the worker pool
    Client->>Gateway: GET /v1/models
    Gateway->>AgentProcess: session/new (reuse process)
    AgentProcess-->>Gateway: model options or configured router alias
    Gateway-->>Client: list of models

    Client->>Gateway: POST /v1/chat/completions
    Gateway->>AgentProcess: session/new, session/prompt
    AgentProcess-->>Gateway: session/update, session/prompt result
    Gateway-->>Client: chat completion
```

## Quick setup

### Install

The inherited gateway command remains **`acpbox`** during the retirement period and prints a deprecation warning. It is no longer the library's primary interface. Publishing is disabled until an operator explicitly approves a release.

LLM via ACP currently pins `agent-client-protocol` to 0.8.1, the SDK version covered by its transport tests. Newer SDK versions require compatibility validation before upgrading.

Platform and agent compatibility evidence is tracked in [docs/agent-compatibility.md](docs/agent-compatibility.md). The repeatable live-agent and client validation procedure is in [docs/validation.md](docs/validation.md). This repository does not currently track a CI workflow.

**Git clone** - use the host launchers so the ACP subprocess inherits the agent installation and sign-in already available on your computer.

```bash
git clone https://github.com/khirazo/llm-via-acp.git
cd llm-via-acp
cp config.example.yaml config.yaml
# edit config.yaml
bash ./llm-via-acp.sh
```

On Windows PowerShell:

```powershell
.\llm-via-acp.ps1
```

The launchers prefer `uv run --locked -- acpbox`, then the checkout's `.venv`, then a prepared Python 3.11+ environment that already contains LLM via ACP. They do not install packages into a global Python environment. Use `-ConfigPath` in PowerShell or `--config` in the shell launcher to select another YAML file; a relative path is resolved from the directory where the launcher was invoked. On Windows PowerShell 5.1, if execution policy blocks the script, run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\llm-via-acp.ps1` once or follow your organization's policy.

On Windows, double-click `create-shortcut.cmd` to create a desktop shortcut that starts the gateway in a console. Confirm before replacing an existing shortcut. Recreate it after moving the checkout. The shortcut uses the launcher's normal configuration selection, including `ACPBOX_CONFIG_PATH` or the checkout's `config.yaml`; prepare the configuration and agent separately. The creator and shortcut bypass PowerShell execution policy only for their respective processes.

Use separate checkouts or separate `UV_PROJECT_ENVIRONMENT` values for Windows and WSL. Their virtual environments are not interchangeable. See [deployment](docs/deployment.md).

1. **Config** – Copy `config.example.yaml` to `config.yaml` and adjust. Every option can also be set via environment (see `.env.example`).

2. **Env** – Host launchers do not read `.env`. Set process environment variables explicitly when needed; these override YAML. See [configuration](docs/config.md).

   **Agent command (Codex or another backend)** – the template selects the Codex ACP adapter. Set `acp.command` in `config.yaml` or `ACPBOX_ACP_COMMAND` as a JSON array of strings to choose another backend.

   | Backend | `config.yaml` | Shell (env) |
   |---------|---------------|-------------|
   | Codex (ACP adapter) | `command: ["npx", "-y", "@agentclientprotocol/codex-acp@2.5.0"]` | `export ACPBOX_ACP_COMMAND='["npx","-y","@agentclientprotocol/codex-acp@2.5.0"]'` |
   | OpenCode | `command: ["opencode", "acp"]` | `export ACPBOX_ACP_COMMAND='["opencode","acp"]'` |
   | Cursor Agent | `command: ["agent", "acp"]` | `export ACPBOX_ACP_COMMAND='["agent","acp"]'` |
   | Claude (ACP adapter) | `command: ["claude-agent-acp"]` | `export ACPBOX_ACP_COMMAND='["claude-agent-acp"]'` |

   A bare executable is resolved using the ACP subprocess `PATH`, including Windows `PATHEXT` for command wrappers. Use an absolute path if the binary is not on `PATH` (e.g. `["/home/you/.local/bin/agent","acp"]`). Cursor Agent must be installed and logged in (`agent login`) so the subprocess can reach your account.

3. **Run** – Start **`acpbox`** with **`ACPBOX_CONFIG_PATH`** (and other env vars) as needed. To handle a few requests concurrently, set `acp.processes: 2` or `ACPBOX_ACP_PROCESSES=2`; the permitted range is 1–8 per worker. The total is `gateway.workers * acp.processes`. Processes share the workspace and agent authentication; check agent concurrency, resource usage and provider limits first. The tested Windows multi-worker startup problem remains unresolved; use one worker there. See [configuration](docs/config.md) for limits and recovery behavior. **`ACPBOX_GATEWAY_THREADS`** is forwarded into **`uvicorn.run`** only if your uvicorn supports a `threads=` argument.

4. **Use** – Point any OpenAI client at `http://localhost:8080/v1` (or your host/port). List models, call chat completions or responses; the gateway translates to ACP and back.

## Agent permissions management

ACP permission requests are denied by default. Set `acp.permission_policy: allow_once` or `ACPBOX_ACP_PERMISSION_POLICY=allow_once` only when automatic one-time approval is intended. This policy applies to all agents; native agent configuration is managed separately by the operator. Interactive approval is not supported. ACPBox never adds `--auto-approve`; configuring that agent flag is unsafe for general gateway use and can bypass permission prompts.

Agent stderr in `pipe` mode is drained and discarded to avoid exposing sensitive output; `stderr_pipe_split` no longer changes this behavior. `inherit` forwards raw agent stderr and requires protected logs.

Chat and Responses POST requests emit a content-free completion diagnostic with a generated request ID, route, HTTP status, outcome, fixed result classification, response phase and elapsed time. Classifications include input rejection, ACP errors, timeouts and tool-bridge rejection; unknown failures use a generic classification. The phase indicates whether a failure was observed before or after response start. Completion describes what the gateway observed while sending the response, not delivery to the client. Uvicorn access logs and agent stderr are separate and may contain sensitive information.

When a request acquires a pooled runner, a diagnostic event links the request ID to a random runner ID. Permission decisions include these IDs, or `request_id=none` when no tracked request is associated. The runner ID remains the same when its agent process is restarted and changes when the runner is recreated. Association means the decision was observed during the runner lease; delayed agent messages can relate to earlier work, so the logs do not establish causation or prove delivery of the permission response. Tool arguments and agent-provided identifiers are not included in these events.

The gateway asks the ACP agent not to use its own tools or execution environment, and to use client-provided tools when available and needed. This is a prompt instruction, not enforcement: an agent can ignore it, and `permission_policy: deny` only affects permission requests the agent actually sends. Agent-specific modes, sandboxing and operating-system controls are separate. The experimental client-tool bridge is enabled by default and supports Chat only; Responses does not support client-defined tools. Set `gateway.client_tools: false` or `ACPBOX_GATEWAY_CLIENT_TOOLS=false` to disable the bridge. Test the instruction with each agent and workload, including translation, because it can affect answers and may conflict with agent or client instructions.

When client tools are offered, the gateway also asks the agent to follow the client's workspace information for file paths instead of assuming its own workspace. The gateway cannot verify the client's workspace; clients must check tool arguments and approve operations.

By default each worker discovers and logs ACP mode, model and effort option IDs at startup. IDs and router aliases may be sensitive, including when logs are forwarded. Set `acp.log_startup_options: false` or `ACPBOX_ACP_LOG_STARTUP_OPTIONS=false` before startup to disable this discovery and its option logs. Agent stderr and other logs are separate. The snapshot is session-specific, may be incomplete, and effort choices apply only to its current model. Discovery can delay readiness and may have agent-specific side effects; failures are best effort and a later request can still fail.

If the agent reports the ACP authentication-required error, complete authentication using that agent's provisioning procedure. The gateway reports `acp_auth_required` during requests; if initialization fails, check the gateway startup logs. Agent error text and data are not exposed to clients.

Native agent configuration is managed separately by the operator; the gateway does not modify it.
The former `/v1/agent` and `/v1/agent/permissions` configuration endpoints have been removed; existing agent configuration files are left untouched.

## Tests

Tests use a mock ACP over stdio (fake subprocess that responds with JSON-RPC). Route tests: `tests/test_models.py`, `tests/test_chat.py`, `tests/test_responses.py`, `tests/test_sessions.py`. Unit tests for mapping, errors, session_store, config, and stdio client in `tests/unit/`. Fixtures in `tests/conftest.py`.

From repo root:

```bash
pip install -e ".[dev]"
pytest tests/ -v
ruff check .
```

## Specifications

- [docs/spec.md](docs/spec.md) – This gateway: OpenAI HTTP API to Agent Client Protocol (stdio).
- [Upstream specification references](docs/upstream-specifications.md) – pinned Agent Client Protocol and OpenAI OpenAPI sources, plus their update procedure.

## Acknowledgments

The design of the experimental client-tool bridge was informed by the ACP integration in [Hermes Agent](https://github.com/NousResearch/hermes-agent), particularly its prompt-based tool conversion. The reviewed reference was Hermes Agent revision `90f5ed2c426c6eb41f8975d243e4f697033ee760`, including [`agent/acp_openai_bridge.py`](https://github.com/NousResearch/hermes-agent/blob/90f5ed2c426c6eb41f8975d243e4f697033ee760/agent/acp_openai_bridge.py) and [`agent/acp_client.py`](https://github.com/NousResearch/hermes-agent/blob/90f5ed2c426c6eb41f8975d243e4f697033ee760/agent/acp_client.py).

## License

This project is licensed under the MIT License, see the [LICENSE](LICENSE) file in the repository root for details.

## Agent workspace and client tools

For experimental client tools, configure `acp.workspace` as an operator-created directory separate from the client workspace where practical. This separation is advisory and does not isolate filesystem access. By default, `gateway.reject_agent_workspace_tool_paths` rejects some generated client tool calls that point into the agent workspace; it is not a security boundary. Existing shared-workspace setups or remote clients may see legitimate calls rejected. After reviewing the trade-off, set `gateway.reject_agent_workspace_tool_paths: false` or `ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS=false` to disable the guard. Review proposed tool paths and approve operations individually. See [configuration](docs/config.md) and [API mapping](docs/api-mapping.md) for details and limitations.
