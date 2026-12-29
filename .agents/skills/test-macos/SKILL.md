---
name: test-macos
description: Run this repository's non-integration unit tests on GitHub-hosted Apple Silicon macOS only when the user requests or approves the run.
---

# Test on macOS through GitHub Actions

Use this skill only when the user explicitly requests macOS/GitHub Actions validation or approves a specific run after Codex explains why it is needed. Do not start a workflow as part of routine development. The workflow has only the `workflow_dispatch` trigger, so it does not run automatically on pushes or pull requests.

Before dispatching, confirm that `gh` is installed and authenticated. The workflow file must already exist on the repository's default branch for GitHub to expose or accept manual dispatch. If it is not present there, report that the change must first be pushed to the default branch; do not push it without authorization.

After approval, dispatch `.github/workflows/macos-unit-tests.yml` with `gh workflow run macos-unit-tests.yml --ref <default-branch>`, find the new run with `gh run list --workflow macos-unit-tests.yml`, and monitor it with `gh run watch <run-id> --exit-status`. If it fails, retrieve the failed logs with `gh run view <run-id> --log-failed` and analyze them.

Report the run URL, result, test counts, skipped tests, and any failure details. The workflow verifies that the GitHub-hosted `macos-latest` runner reports `arm64` before running tests. Do not describe an unstarted or failed run as successful macOS validation.
