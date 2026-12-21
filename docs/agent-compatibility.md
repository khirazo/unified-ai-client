# Agent and Platform Compatibility

ACPBox's fake-agent tests validate its ACP client behavior without installing or authenticating a real agent. Passing those tests establishes ACPBox behavior on the tested runner; it does not establish compatibility with a particular agent release.

## ACPBox platform validation

This repository does not currently track a GitHub Actions workflow. The following records are local test results from the stated dates, not evidence that later changes were verified on every platform.

| Environment | Evidence available as of 2026-11-29 | Qualification |
| --- | --- | --- |
| Windows, Python 3.11.16 | Full non-integration suite, Ruff, and Windows launcher/fake-agent checks passed locally. | Historical local Windows evidence. |
| WSL Ubuntu, Python 3.12.3 | Full non-integration suite, Ruff, and Bash launcher/fake-agent checks passed. | WSL/Linux compatibility evidence only; not native Linux validation. |
| Native Linux | Not run locally. | Native Linux remains unverified. |
| Native macOS | Not run locally. | Native macOS remains unverified. |

The three POSIX permission tests are intentionally skipped on Windows because Windows `chmod` does not restrict directory writes. A later WSL run on `/mnt/d` could not validate these permission tests because `chmod` did not restrict writes there; native Linux filesystem verification remains outstanding.

## Live-agent observations

IBM Bob Shell 2.1.0 (`8afc0007b`) received limited Windows x64 validation of text requests, a configured router alias, invalid selection rejection, disconnect recovery, and one file-write permission scenario. These observations do not establish compatibility for other versions, platforms, tools, or all error paths. During one tool-session interrupt, the listener closed but a uv-spawned Python process remained and was manually terminated; clean shutdown through a normal interactive console was not verified in that test. Fake-agent results do not establish real-agent compatibility.

## ACP SDK

`agent-client-protocol` is pinned to `0.8.1`, the SDK version currently covered by transport tests. Do not widen or upgrade the pin until the required compatibility behavior is validated and documented.
