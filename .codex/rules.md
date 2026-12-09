# Codex project rules

Detailed project rules live in `.codex/rules/*.md`. They use flat front matter
with `description`, `globs`, and `alwaysApply`; `.codex/hooks/attach_rules.py`
parses that metadata without a YAML dependency.

## Delivery

| Trigger | Rules attached |
| --- | --- |
| `SessionStart` | Every rule with `alwaysApply: true` |
| `PreToolUse` for `apply_patch`, `Edit`, or `Write` | Matching `globs`, once per rule per session |

The hook fails open: malformed input or a malformed rule produces no extra
context and never blocks an edit. It requires `python3` and project hook trust.

## Rule index

| Rule | Applies to | Attachment |
| --- | --- | --- |
| `workflow.md` | BDD/TDD, docs sync, final checks, rule maintenance | always |
| `testing.md` | pytest layout, fixtures, `MockRunner`, fake stdio agents, isolation | always |
| `architecture.md` | Runtime invariants, layers L0-L4, allowed dependencies | always |
| `code-style.md` | Typing, async, errors, logging, language | always |
| `implementation-order.md` | Layer-by-layer implementation order | `acpbox/**/*.py` |
| `api-layer.md` | FastAPI routes, error codes, SSE contract | `acpbox/routes/**/*.py`, `acpbox/main.py`, `acpbox/schemas.py`, `acpbox/errors.py` |
| `core-modules.md` | ACP stdio and Windows job launcher, mapping, agents, config, session store, host launchers and configuration samples | See that rule's `globs` |

## Maintenance

1. Keep `.codex/rules/` as the only detailed-rule source.
2. Preserve a rule's front matter when changing its scope. Update this index and
   the table in `AGENTS.md` when adding, removing, renaming, or re-scoping a rule.
3. Run `/hooks` once after cloning and again after changing `.codex/hooks.json`
   or `.codex/hooks/attach_rules.py`. Restart the Codex session after changing a
   rule so its `SessionStart` context is refreshed.
