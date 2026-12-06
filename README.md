# LLM via ACP

OpenAI-compatible HTTP API that acts as a **gateway to the Agent Client Protocol (ACP)**. Clients use the usual OpenAI endpoints (`/v1/models`, `/v1/chat/completions`, `/v1/responses`); the gateway runs the API with **uvicorn** and keeps **one ACP agent process per worker** over **stdio** (JSON-RPC), not HTTP.

> **Project status:** LLM via ACP is an independent, unofficial project derived from ACPBox. To preserve compatibility, its Python distribution name, `acpbox` CLI, Python module, API contract, and `ACPBOX_*` environment variables remain unchanged.

## Problem

Many tools and SDKs expect an OpenAI-style API. ACP agents (e.g. [OpenCode](https://github.com/sst/opencode) via `opencode acp`, or **Cursor Agent** via `agent acp`) speak the [Agent Client Protocol](https://agentclientprotocol.com) over stdin/stdout. This gateway provides a single HTTP entry point: one base URL, OpenAI-shaped API, with one ACP binary instance per uvicorn worker.

An opt-in experimental client-tool bridge supports Chat function calls with limited schemas in JSON and SSE responses. It relies on agent-generated text, so behavior and client compatibility are not guaranteed; see [API mapping](docs/api-mapping.md) before enabling it.

## How it works

1. **Config** – YAML and env define the agent command, env vars, and **workspace** (`ACPBOX_ACP_WORKSPACE`, default `./workspace`; Docker `/workspace`) passed as ACP `session/new` `cwd`.
2. **One ACP process per worker** – The app runs under **uvicorn**. In lifespan each worker starts **one** ACP agent subprocess and keeps it for the worker's lifetime. With 8 workers you get 8 ACP binary instances. ACP uses **stdio** only (JSON-RPC, newline-delimited).
3. **Reuse per request** – Each request in that worker uses the same process: `session/new` -> optional `session/set_mode` -> `session/prompt`, then the response is returned. The process is not terminated after each request.
4. **Translation** – OpenAI requests are converted to ACP JSON-RPC; ACP content (e.g. `session/update` agent_message_chunk) is converted back to OpenAI chat/responses format.
   - `GET /v1/models` – Discovers model selection options from a new agent session, or exposes an explicitly configured router model ID.
   - `POST /v1/chat/completions` – `model` selects an advertised LLM model or configured router ID; `reasoning_effort` selects an advertised effort. Agent mode is configured separately. Text-only input; supports JSON and SSE responses.
   - `POST /v1/responses` – Same; text-only input, non-streaming; optional `chat_id` for client-side continuity; **`acp.steps`** when present, like chat.
   - `GET /v1/agent` – Returns info about the current agent (type, config path, known permissions, writable status).
   - `GET/PUT/PATCH /v1/agent/permissions` – Read and manage agent permissions at runtime. Changes are written to the agent's native config file and apply to all future requests. See [docs/api-mapping.md](docs/api-mapping.md).

See [docs/spec.md](docs/spec.md) and [upstream specification references](docs/upstream-specifications.md) for details.

```mermaid
sequenceDiagram
    participant Client
    participant Gateway
    participant AgentProcess

    Note over Gateway,AgentProcess: One ACP process per uvicorn worker (started in lifespan)
    Client->>Gateway: GET /v1/models
    Gateway->>AgentProcess: initialize, session/new (reuse process)
    AgentProcess-->>Gateway: modes (e.g. plan, build)
    Gateway-->>Client: list of models

    Client->>Gateway: POST /v1/chat/completions
    Gateway->>AgentProcess: session/new, session/prompt (same process)
    AgentProcess-->>Gateway: session/update, session/prompt result
    Gateway-->>Client: chat completion
```

## Quick setup

### Install

The compatible distribution name and command remain **`acpbox`** (uvicorn-driven server, see `pyproject.toml`). Independent PyPI and Docker publishing are disabled until an operator explicitly approves a release.

LLM via ACP currently pins `agent-client-protocol` to 0.8.1, the SDK version covered by its transport tests. Newer SDK versions require compatibility validation before upgrading.

Platform and agent compatibility evidence, including the limited IBM Bob observation, is tracked in [docs/agent-compatibility.md](docs/agent-compatibility.md). The repeatable live-agent and client validation procedure is in [docs/validation.md](docs/validation.md). A configured CI matrix is not evidence until its jobs have passed.

**pipx** - isolated install, good for a long-lived CLI. You still need a **`config.yaml`** (copy [`config.example.yaml`](config.example.yaml) from this repo, or from [GitHub](https://github.com/khirazo/llm-via-acp/blob/main/config.example.yaml)).

```bash
pipx install acpbox
ACPBOX_CONFIG_PATH=./config.yaml acpbox
```

Upgrade later with `pipx upgrade acpbox`. Try once without installing globally:

```bash
ACPBOX_CONFIG_PATH=./config.yaml acpbox
```

**pip**

```bash
pip install acpbox
ACPBOX_CONFIG_PATH=./config.yaml acpbox
```

**Git clone (recommended for local ACP agents)** - use the host launchers so the ACP subprocess inherits the agent installation and sign-in already available on your computer.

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

Use separate checkouts or separate `UV_PROJECT_ENVIRONMENT` values for Windows and WSL. Their virtual environments are not interchangeable. Docker and Docker Compose remain supported for container deployment; see [docs/deployment.md](docs/deployment.md).

1. **Config** – Copy `config.example.yaml` to `config.yaml` and adjust. Every option can also be set via environment (see `.env.example`).

2. **Env** – Copy `.env.example` to `.env` and set values. All options (`ACPBOX_CONFIG_PATH`, `ACPBOX_ACP_*`, `ACPBOX_GATEWAY_*`) can be configured via env.

   **Agent command (OpenCode vs Cursor)** – set `acp.command` in `config.yaml` or `ACPBOX_ACP_COMMAND` as a JSON array of strings.

   | Backend | `config.yaml` | Shell (env) |
   |---------|---------------|-------------|
   | OpenCode | `command: ["opencode", "acp"]` | `export ACPBOX_ACP_COMMAND='["opencode","acp"]'` |
   | Cursor Agent | `command: ["agent", "acp"]` | `export ACPBOX_ACP_COMMAND='["agent","acp"]'` |
   | Claude (ACP adapter) | `command: ["claude-agent-acp"]` | `export ACPBOX_ACP_COMMAND='["claude-agent-acp"]'` |
   | Codex (ACP adapter) | `command: ["codex-acp"]` | `export ACPBOX_ACP_COMMAND='["codex-acp"]'` |

   A bare executable is resolved using the ACP subprocess `PATH` (including Windows `PATHEXT`, so an npm `bob.cmd` wrapper can be used as `command: ["bob", "acp"]`). Use an absolute path if the binary is not on `PATH` (e.g. `["/home/you/.local/bin/agent","acp"]`). Cursor Agent must be installed and logged in (`agent login`) so the subprocess can reach your account.

3. **Run** – Start **`acpbox`** with **`ACPBOX_CONFIG_PATH`** (and other env vars) as needed. Use **`gateway.workers`** in YAML or **`ACPBOX_GATEWAY_WORKERS`** for worker count (one ACP subprocess per worker). **`ACPBOX_GATEWAY_THREADS`** is forwarded into **`uvicorn.run`** only if your uvicorn supports a `threads=` argument (many builds do not; ASGI uses **asyncio** per process).

Or with Docker Compose (reads `.env` and runs the **`acpbox`** service). Set **`AGENTS`** in `.env` to install missing agent binaries at container startup (comma-separated `opencode`, `cursor`, `claude`, `codex`). Runtime **`ACPBOX_ACP_COMMAND`** must match the installed binary (see Agent command table above). The image **CMD** is **`acpbox`** (uvicorn inside **`acpbox.main.run`**), with **`ACPBOX_GATEWAY_WORKERS`** and **`ACPBOX_GATEWAY_THREADS`** passed through the environment.

4. **Use** – Point any OpenAI client at `http://localhost:8080/v1` (or your host/port). List models, call chat completions or responses; the gateway translates to ACP and back.

## Agent permissions management

ACP permission requests are denied by default. This changes the previous automatic approval behavior for existing deployments: set `acp.permission_policy: allow_once` or `ACPBOX_ACP_PERMISSION_POLICY=allow_once` only when automatic one-time approval is intended. This policy applies to all agents and is separate from `/v1/agent/*` native configuration. Interactive approval is not supported. ACPBox never adds `--auto-approve`; configuring that agent flag is unsafe for general gateway use and can bypass permission prompts.

Agent stderr in `pipe` mode is drained and discarded to avoid exposing sensitive output; `stderr_pipe_split` no longer changes this behavior. `inherit` forwards raw agent stderr and requires protected logs.

If the agent reports the ACP authentication-required error, complete authentication using that agent's provisioning procedure. The gateway reports `acp_auth_required` during requests; if initialization fails, check the gateway startup logs. Agent error text and data are not exposed to clients.

The gateway detects the agent type from `acp.command` and exposes endpoints to manage its permissions at runtime. Supported agents:

| Agent | Command | Config file | Permission format |
|-------|---------|-------------|-------------------|
| OpenCode | `opencode acp` | `{workspace}/opencode.json` | `"permission": {"read": "allow", ...}` |
| Claude | `claude-agent-acp` | `{workspace}/.claude/settings.json` | `"permissions": {"allow": [...], "deny": [...]}` |
| Codex | `codex-acp` | `{workspace}/codex.json` | `"permission": {...}` + `approval_mode` |
| Cursor | `agent acp` | `{workspace}/.cursor/settings.json` | `"permission": {...}` |

Permissions are written to the agent's native config file on disk. Since each request creates a new ACP session (`session/new`), the agent picks up updated permissions on the next request.

**Presets** let you flip permissions in bulk: `allow_all` (full access), `deny_all` (lock everything down), `ask_all` (OpenCode only). Combine a preset with explicit overrides to allow only specific tools:

```bash
curl -X PUT http://localhost:8080/v1/agent/permissions \
  -H 'Content-Type: application/json' \
  -d '{"preset": "deny_all", "permissions": {"atlassian_*": "allow"}}'
```

The `writable` field in responses indicates whether the config file can be written to. If it is read-only, write endpoints return 403.

See [docs/api-mapping.md](docs/api-mapping.md) for full endpoint reference.

## Tests

Tests use a mock ACP over stdio (fake subprocess that responds with JSON-RPC). Route tests: `tests/test_models.py`, `tests/test_chat.py`, `tests/test_responses.py`, `tests/test_sessions.py`. Agent config tests: `tests/test_agent_config.py` (adapters, detection, API, writability). Unit tests for mapping, errors, session_store, config, and stdio client in `tests/unit/`. Fixtures in `tests/conftest.py`.

From repo root:

```bash
pip install -e ".[dev]"
pytest tests/ -v
ruff check .
```

## Adding your own ACP in Docker

Build an image that includes **acpbox** and your ACP agent binary (e.g. `opencode acp`). Set `acp.command` and `acp.env` in config or `.env`. The server runs with **uvicorn** via **`acpbox`**; each worker starts one ACP process in lifespan. To run 8 ACP instances, set **`ACPBOX_GATEWAY_WORKERS=8`** (or **`gateway.workers`** in YAML). See [docs/deployment.md](docs/deployment.md).

## Specifications

- [docs/spec.md](docs/spec.md) – This gateway: OpenAI HTTP API to Agent Client Protocol (stdio).
- [Upstream specification references](docs/upstream-specifications.md) – pinned Agent Client Protocol and OpenAI OpenAPI sources, plus their update procedure.

## License

This project is licensed under the MIT License, see the [LICENSE](LICENSE) file in the repository root for details.
