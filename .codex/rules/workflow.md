---
description: BDD/TDD workflow for features, bug fixes, docs sync, final checks, and Codex rule maintenance
globs: acpbox/**/*.py, tests/**/*.py, docs/**/*.md, README.md
alwaysApply: true
---

# Workflow: BDD/TDD for Features, Bugs, and Docs

Tests are the long-term memory of LLM via ACP. Behavior is specified by a test first and implemented second. Changes are built in layers (see `.codex/rules/architecture.md` and `.codex/rules/implementation-order.md`): start in the lowest layer the change touches and move upward only after that layer is green.

## Environment

- Python >= 3.11. Use the repo-local environment managed by `uv`:
  ```bash
  uv sync --locked --extra dev
  ```
- `Config.load()` reads `ACPBOX_*` variables, so make sure your shell does not leak them into test runs.
- Tests never need real agent binaries, API keys, or network access.

## New Features

Triggers: "feature", "add", "implement", "support", "фича", "добавить", "реализовать".

Do not skip or reorder steps: failing test -> confirm red -> implement -> green -> full suite -> docs -> report.

1. **Describe the behavior as a test** at the lowest layer that owns it (layers in `.codex/rules/architecture.md`):
   - OpenAI <-> ACP translation, `acp.steps` summaries -> `tests/unit/test_mapping.py`;
   - config parsing and env overrides -> `tests/unit/test_config.py`;
   - agent detection, adapters, `/v1/agent/*` -> `tests/test_agent_config.py`;
   - HTTP contract of models/chat/responses/sessions -> `tests/test_<route>.py` with the `client` fixture;
   - stdio transport (`AcpRunner`) -> a test module that drives a fake ACP agent subprocess (see `.codex/rules/testing.md`).
   Assert observable outcomes: HTTP status, JSON body, SSE chunk sequence, files written to the workspace, JSON-RPC messages sent to the agent.
2. **Confirm red.** Run only the new test, e.g. `uv run --locked -- pytest tests/unit/test_mapping.py::TestX::test_y -v`. It must fail for the expected reason, not because of an import error or a typo.
3. **Implement the minimum** in that layer, following `.codex/rules/code-style.md`. If the feature spans layers, repeat steps 1-3 per layer, bottom-up (`.codex/rules/implementation-order.md`).
4. **Confirm green** for the new test.
5. **Run the full suite** (see Final Verification). Everything must be green.
6. **Sync docs and operator samples** in the same change (see Documentation Sync).
7. **Report** (see Report).

## Bug Fixes

Triggers: "bug", "fix", "error", "broken", "баг", "ошибка", "исправить".

1. **Reproduce with a test** that fails on the current code. Name it after the correct behavior, e.g. `test_put_preset_with_invalid_value_does_not_write_config`.
2. **Confirm red** and check that it fails for the reported reason.
3. **Fix in the lowest layer that owns the defect.** Do not patch around a transport or mapping bug inside a route.
4. **Confirm green**, then run the full suite.
5. Fix the docs if they described the wrong behavior. Report.

## Documentation Sync

User-facing documentation is `README.md` plus `docs/`. Keep it truthful in the same change:

| You changed | Also update |
|---|---|
| Endpoint, request/response field, status code, SSE format | `docs/api-mapping.md`, API table in `docs/spec.md`, README "How it works" |
| ACP call sequence, runner lifecycle, permission replies | `docs/acp-lifecycle.md`, `docs/spec.md` |
| Config field or env var | `acpbox/config.py`, `config.example.yaml`, `.env.example`, `docs/config.md`, `docker-compose.yaml` when exposed there |
| Supported agent, agent install, Docker image | `acpbox/agents/`, `entrypoint.sh`, `Dockerfile`, `docs/deployment.md`, README agent tables |

`docs/upstream-specifications.md` records canonical upstream specification URLs and fixed references. Do not add upstream checkouts or Gitlinks to this repository.

## Final Verification

Choose validation that matches the change scope before calling a task done.

### Behavior-affecting changes

For code, configuration, API contracts, agent support, operator files, or any
other change that can alter runtime behavior:

1. Check that the lockfile is current:
   ```bash
   uv lock --check
   ```
2. Run the full non-integration suite:
   ```bash
   uv run --locked -- pytest tests/ -v -m "not integration" --cov=acpbox --cov-report=term-missing
   ```
   All tests must pass, and coverage of the modules you touched must not drop.
3. Run `ruff check .` and fix the findings. Never reformat files you did not change.
4. Codex rule maintenance (below) when any rule file changed.
5. Only then write the report.

### Documentation-only and rule-only changes

For changes limited to documentation or Codex rules that do not alter executable
code, configuration, API contracts, or runtime behavior, do not run the project
lock check, test suite, or linter solely because of the documentation change.
Instead, inspect the changed text and validate the affected paths, commands,
links, and cross-references. Run any focused validation required by the content
changed. Follow Codex rule maintenance (below) when a rule file changed.

## Report

Keep it short:
- behavior added or fixed;
- tests added or changed (red first, then green);
- validation performed; include the full suite result and coverage of touched
  modules for behavior-affecting changes;
- docs and operator files updated;
- Codex rule files updated, if any.

## Codex Rule Maintenance

When any file under `.codex/rules/` changes:

1. Keep `.codex/rules/` as the only detailed-rule source. Preserve `description`, `globs`, and `alwaysApply` unless the intended scope changes.
2. Keep rule files and `AGENTS.md` in **English** unless the maintainer requests another language.
3. When adding, renaming, removing, or re-scoping a rule, refresh the index in `.codex/rules.md` and the rule table in `AGENTS.md`.
4. Run `/hooks` after changing `.codex/hooks.json` or `.codex/hooks/attach_rules.py`; restart the Codex session after changing a rule so the SessionStart context is refreshed.
5. Report the rule files changed and their intended scope.

## References

- `.codex/rules/testing.md`
- `.codex/rules/code-style.md`
