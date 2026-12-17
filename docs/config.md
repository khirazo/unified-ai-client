# Configuration

Chat and Responses POST requests log an internally generated request ID, fixed route name, HTTP status, observed completion outcome, fixed result classification, response phase and elapsed time. Results include `success`, `input_rejected`, `acp_error`, `timeout`, `tool_rejected`, `cancelled`, `incomplete`, and `error`. The phase indicates whether failure was observed before or after response start; successful responses report `after_response`. Unknown errors use a generic classification. These events do not include request or response content. An HTTP completion event does not prove client delivery, and agent stderr and Uvicorn access logs are separate sources of potentially sensitive information.

For client tools, consider setting `acp.workspace` to an operator-created, nearly empty directory dedicated to the agent and separate from the client's working directory. The gateway does not create or protect this directory, prevent access outside it, or modify existing workspace files. The path guard is enabled by default and can reject legitimate calls in existing shared-workspace configurations or when a remote client uses the same path string for a different location. After reviewing that risk, operators can set `gateway.reject_agent_workspace_tool_paths: false` in YAML or `ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS=false` in the environment. Environment settings override YAML. Disabling the guard removes this check; individual tool approval remains important.

The repository contains `.acp-workspace/.gitignore`, so a fresh checkout has the default directory while ignoring its other contents. Relative paths are resolved from the gateway process working directory, not the configuration file directory; host launchers enter the repository root, but direct launches from elsewhere must supply an existing workspace. Existing explicit `workspace` settings, including `./workspace`, continue to take precedence; no files are moved automatically.

**LLM via ACP** is configured via a YAML file and/or process environment variables. Explicit environment values override YAML; YAML overrides application defaults. Use `config.example.yaml` as a template. Host launchers do not load `.env`; set process environment variables explicitly.

## Host launchers

From a checkout, `llm-via-acp.ps1` on Windows and `llm-via-acp.sh` on macOS, Linux, or WSL require a YAML file and export its absolute path as `ACPBOX_CONFIG_PATH`. They prefer `uv run --locked -- acpbox`, then a checkout-local `.venv`, then a prepared Python 3.11+ environment with ACPBox already installed. Use `-ConfigPath <path>` in PowerShell or `--config <path>` in the shell launcher when the YAML file is not the checkout's `config.yaml`.

See [agent and platform compatibility](agent-compatibility.md) for tested platform evidence and the limits of IBM Bob validation. See the [agent validation runbook](validation.md), including its [IBM Bob profile](validation.md#ibm-bob-profile), for the isolated direct-gateway and client E2E procedure.

`config.example.yaml` selects the Codex ACP adapter by default and includes disabled IBM Bob Shell, Claude ACP, and OpenCode profiles. The Claude and active Codex examples use pinned `npx` launch commands used for isolated validation. Use an isolated workspace for live checks, retain `permission_policy: deny`, and do not place credentials in the YAML file.

## YAML structure

```yaml
acp:
  command: ["npx", "-y", "@agentclientprotocol/codex-acp@2.5.0"]
  env: {}
  workspace: "./.acp-workspace"
  processes: 1
gateway:
  client_tools: true
  host: "127.0.0.1"
  port: 8080
  workers: 1
  threads: 1
```

## Fields

### `acp`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `command` | list of strings | `["opencode", "acp"]` | Application fallback command when no YAML or environment value is set. The distributed YAML template instead selects Codex ACP. Command to start the ACP agent (subprocess argv). Used for every request (including `GET /v1/models`); communication is over stdio. |
| `env` | map string -> string | `{}` | Extra environment variables for the ACP process. Merged over current env. |
| `workspace` | string | `./.acp-workspace` | Agent directory for ACP `session/new` as `cwd` (resolved relative to the gateway process working directory). Override with **`ACPBOX_ACP_WORKSPACE`**. The directory must already exist. |
| `processes` | integer | 1 | Independent ACP processes per worker, 1-8. Env: `ACPBOX_ACP_PROCESSES`; legacy alias: `ACP_PROCESSES`. |
| `permission_policy` | `deny` or `allow_once` | `deny` | Policy for ACP permission requests. `allow_once` automatically selects an offered one-time approval; if unavailable, the request is cancelled. Env: `ACPBOX_ACP_PERMISSION_POLICY`. |
| `mode` | string or null | null | Optional agent mode selected per session. Env: `ACPBOX_ACP_MODE`. |
| `default_effort` | string or null | null | Effort when the request omits one. Env: `ACPBOX_ACP_DEFAULT_EFFORT`. |
| `router_model` | string or null | null | Explicit logical model ID for an agent router without a model selector. Env: `ACPBOX_ACP_ROUTER_MODEL`. |
| `log_startup_options` | boolean | true | Discover and log option IDs at startup. Env: `ACPBOX_ACP_LOG_STARTUP_OPTIONS`. Set false to skip the discovery session and option logs. |

**Models:** `GET /v1/models` reports agent-advertised model configuration options, or the explicitly configured router model ID. Agent modes are not OpenAI model IDs.

`router_model` is valid only when the agent does not advertise a model configuration option. ACPBox rejects a configured router model when an agent model selector is present, rather than hiding a selectable model behind an alias. Use `acp.env` for an agent-specific model pin and verify the resulting capability list before sending a request; see the [validation runbook](validation.md#model-selection).

**Agent config:** Manage agent-native configuration separately using the agent's own documentation. The gateway does not edit it.

`acp.stderr: pipe` drains and discards agent stderr, including long lines. This changes earlier behavior that forwarded the contents; `stderr_pipe_split` is retained for compatibility but has no effect. `inherit` forwards raw stderr and can expose sensitive data to logs.

### `gateway`

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `client_tools` | boolean | `true` | Enable the experimental Chat client-tool bridge. Set to `false` to disable it. Agent output is prompt-mediated and not guaranteed; see [API mapping](api-mapping.md). Env: `ACPBOX_GATEWAY_CLIENT_TOOLS`. |
| `reject_agent_workspace_tool_paths` | boolean | `true` | Reject generated client tool calls containing an absolute path within the agent workspace. May reject legitimate shared or remote client paths; set to `false` if appropriate after reviewing the trade-off. Env: `ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS`. |
| `host` | string | `127.0.0.1` | Host to bind the gateway HTTP server. Explicitly set `0.0.0.0` to listen on all IPv4 interfaces. |
| `port` | integer | 8080 | Port for the gateway. |
| `workers` | integer | 1 | Uvicorn worker **processes** (minimum 1). Total ACP processes are `workers * acp.processes`. |
| `threads` | integer | 1 | Passed to **`uvicorn.run`** only if supported. Typical uvicorn ASGI builds have **no** `threads=` parameter (asyncio event loop per process). |

## Environment variables

| Env var | Section | Description |
|---------|---------|-------------|
| `ACPBOX_CONFIG_PATH` | - | Path to YAML config. If empty or unset, no file is loaded; an explicitly selected missing or invalid file causes startup to fail. |
| `ACPBOX_ACP_COMMAND` | acp | JSON array of strings, e.g. `["npx", "-y", "@agentclientprotocol/codex-acp@2.5.0"]`. Empty or unset leaves the YAML value or application default unchanged. |
| `ACPBOX_ACP_ENV` | acp | JSON object for extra env. |
| `ACPBOX_ACP_WORKSPACE` | acp | Agent directory for ACP `session/new` cwd. Default `./.acp-workspace`. |
| `ACPBOX_ACP_PROCESSES` | acp | ACP processes per worker, from 1 to 8; default 1. |
| `ACPBOX_ACP_PERMISSION_POLICY` | acp | `deny` (default) or `allow_once`. The legacy alias is `ACP_PERMISSION_POLICY`. |
| `ACPBOX_GATEWAY_HOST` | gateway | Host to bind. |
| `ACPBOX_GATEWAY_CLIENT_TOOLS` | gateway | Enable or disable experimental Chat client tools; defaults to `true`. Legacy alias: `GATEWAY_CLIENT_TOOLS`. |
| `ACPBOX_GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS` | gateway | Enable or disable the agent workspace path guard; defaults to `true`. Legacy alias: `GATEWAY_REJECT_AGENT_WORKSPACE_TOOL_PATHS`. |
| `ACPBOX_GATEWAY_PORT` | gateway | Port. |
| `ACPBOX_GATEWAY_WORKERS` | gateway | Uvicorn worker process count. |
| `ACPBOX_GATEWAY_THREADS` | gateway | Used only if **`uvicorn.run`** in your environment accepts **`threads`**. |

Each process uses the same command, workspace, environment and authentication state. Concurrent agent operations
can conflict in that workspace or hit provider limits; validate the chosen agent and workload before increasing
the count. Requests wait when all processes are busy; the gateway does not impose a separate queue limit or
fairness guarantee. Capabilities and models are snapshots from one available process. Selection is revalidated
for the process handling each request. Startup fails if any process fails to initialize.

On the tested Windows Python 3.14/Uvicorn 0.55 combination, `gateway.workers > 1` cannot launch ACP processes.
Use one worker and configure `acp.processes` for parallelism; this does not fix multi-worker startup. Session
records remain in-memory and isolated per Uvicorn worker.

## Examples

**Minimal (env only):**

```bash
export ACPBOX_ACP_COMMAND='["npx","-y","@agentclientprotocol/codex-acp@2.5.0"]'
export ACPBOX_ACP_WORKSPACE=./.acp-workspace
export ACPBOX_GATEWAY_PORT=8080
acpbox
```

**File + override:**

```bash
ACPBOX_CONFIG_PATH=config.yaml ACPBOX_GATEWAY_PORT=9090 python -m acpbox.main
```
