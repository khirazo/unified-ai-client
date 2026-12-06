# LLM via ACP - Agent Brief

LLM via ACP is an independent, unofficial OpenAI-compatible HTTP gateway (FastAPI + uvicorn) for Agent Client Protocol (ACP) agents, derived from ACPBox. It preserves the `acpbox` Python distribution, CLI, module/API names, and `ACPBOX_*` environment variables for compatibility. Each uvicorn worker spawns one ACP agent subprocess (OpenCode `opencode acp`, Cursor `agent acp`, Claude `claude-agent-acp`, Codex `codex-acp`) and talks newline-delimited JSON-RPC 2.0 to it over stdio. Clients call `/v1/models`, `/v1/chat/completions` (JSON or SSE), and `/v1/responses`; `/v1/agent/*` manages agent permissions by editing the agent's native config file inside the workspace.

If `AGENTS.local.md` exists, read it for environment-specific instructions. It is local and gitignored.

## Repository Map

- `acpbox/` - the package:
  - `config.py`, `schemas.py`, `session_store.py`, `acp_stdio.py`, `agents/base.py` - foundation layer, no project imports;
  - `errors.py`, `mapping.py`, `agents/<agent>.py` - translation and agent config adapters;
  - `agents/__init__.py` - agent registry and detection by command basename;
  - `routes/` - thin FastAPI routers (models, chat, responses and sessions, agent_config);
  - `main.py`, `cli.py` - app factory, lifespan with the per-worker `AcpRunner`, uvicorn entrypoint.
- `tests/` - `conftest.py` (`MockRunner`, `app`, `client`), route tests `test_*.py`, pure unit tests in `tests/unit/`.
- `docs/` - `spec.md`, `api-mapping.md`, `acp-lifecycle.md`, `config.md`, `deployment.md`, and `upstream-specifications.md`. Consult the latter for canonical upstream specification URLs and fixed references; do not vendor upstream checkouts into this repository.
- Operator files - `config.example.yaml`, `.env.example`, `Dockerfile`, `docker-compose.yaml`, `entrypoint.sh`.
- `workspace/` - default ACP `cwd` for local runs; its contents are gitignored.

## Commands

```powershell
# Setup (Python >= 3.11)
uv sync --locked --extra dev

# Full test suite
uv run --locked -- pytest tests/ -v -m "not integration" --cov=acpbox --cov-report=term-missing

# Run the gateway locally on Windows
Copy-Item config.example.yaml config.yaml
.\llm-via-acp.ps1 --config .\config.yaml
```

```bash
# Run the gateway locally on POSIX
cp config.example.yaml config.yaml
bash ./llm-via-acp.sh --config ./config.yaml
```

```powershell
# Docker from this Windows checkout (via WSL)
wsl --cd "C:\workspace\llm-via-acp" -e docker compose up --build acpbox
```

Run `ruff check .` for linting. No `pre-commit` is configured yet.

## Non-Negotiables

- **BDD/TDD.** New behavior and bug fixes start with a failing test that describes the observable outcome; the full suite is green before work is reported.
- **Layered cake.** Implement bottom-up: foundation, then translation and adapters, then registry, then routes, then composition. Routes stay thin; ACP protocol details stay in `acp_stdio.py`.
- **Contract.** OpenAI-shaped responses are a public API; errors are always `{"error": {"code", "message", ...}}`.
- **No real agents in tests.** Use `MockRunner`, `monkeypatch`, `tmp_path`, or a fake stdio agent script. No network, no API keys.
- **Docs in the same change.** Behavior, config, or agent support changes update `docs/`, README, and operator samples together.
- **English** for code comments and every agent rule file.
- **No secrets** in the repository; keys live in `.env` or the environment.
- **Publishing is manual and separately approved.** No GitHub Actions workflows are tracked. Merging into `main` must not publish tags, PyPI packages, or Docker images. If a release is requested, define and approve its manual procedure first; the version continues to come from git tags and must never be set by hand.

## Detailed Rules

`.codex/rules/` is the source of truth for detailed Codex rules. The project hook bridge in `.codex/` attaches always-on rules at session start and path-matched rules before edits.

| Topic | Codex rule | Attachment |
|---|---|---|
| Workflow (BDD/TDD, docs sync, final checks, rule maintenance) | `.codex/rules/workflow.md` | always |
| Testing (layout, fixtures, fakes, isolation) | `.codex/rules/testing.md` | always |
| Architecture (runtime invariants, layers, boundaries) | `.codex/rules/architecture.md` | always |
| Code style (typing, async, errors, language) | `.codex/rules/code-style.md` | always |
| Implementation order (layer by layer) | `.codex/rules/implementation-order.md` | `acpbox/**/*.py` |
| API layer (routes, error codes, SSE) | `.codex/rules/api-layer.md` | `acpbox/routes/**/*.py`, `acpbox/main.py`, `acpbox/schemas.py`, `acpbox/errors.py` |
| Core modules (transport, mapping, adapters, config, deployment) | `.codex/rules/core-modules.md` | `acpbox/acp_stdio.py`, `acpbox/mapping.py`, `acpbox/config.py`, `acpbox/session_store.py`, `acpbox/agents/**/*.py`, operator files |

## Codex

Codex does not natively attach rules by glob, so `.codex/hooks.json` wires `.codex/hooks/attach_rules.py` to read `.codex/rules/*.md`:

- `SessionStart` injects every rule with `alwaysApply: true`;
- `PreToolUse` on `apply_patch` / `Edit` / `Write` injects rules whose `globs` cover the patched files, once per rule per session.

The index of rules and their attachment is in `.codex/rules.md`. Codex tracks hooks by content hash: run `/hooks` once per clone and again after any change to `.codex/hooks.json` or `.codex/hooks/attach_rules.py`. Restart the Codex session after changing a rule so SessionStart context is refreshed. The hook requires `python3`.

## Maintaining Codex Rules

Keep `.codex/rules/` as the only detailed-rule source. When adding, removing, renaming, or re-scoping a rule, update `.codex/rules.md` and the table above in the same change. The exact procedure is the "Codex Rule Maintenance" section of `.codex/rules/workflow.md`.
