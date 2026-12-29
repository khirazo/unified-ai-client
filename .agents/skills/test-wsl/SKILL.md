---
name: test-wsl
description: Run this repository's non-integration unit suite in Linux under WSL when the user requests WSL/Linux validation or approves it after Codex explains why it is needed.
---

# Test in WSL

Use this skill only for explicit WSL/Linux validation requests or after the user approves a specific run. Do not run WSL tests as a routine part of every development task. If Codex decides Linux validation is needed, explain the reason and wait for the user's approval before starting WSL or running tests.

Run `scripts/test-wsl.ps1` from the repository. Pass `-Approved` only after the user has explicitly requested or approved this test run. The script uses the default WSL distribution and refuses to continue if Linux `uv` is unavailable or only a Windows `uv.exe` is found.

The script sets `UV_PROJECT_ENVIRONMENT` to `$HOME/.cache/uv/venvs/unified-ai-client-wsl` inside WSL before syncing or running tests. This keeps the Linux virtual environment outside the Windows checkout and separate from the Windows `.venv`. It runs the locked non-integration test suite and reports the WSL result as Linux validation; Windows-only tests are expected to skip there.

Report the selected distro if known, the Linux `uv` path, test result, skipped tests, and any failure details. Do not describe WSL results as native Windows or macOS validation.
