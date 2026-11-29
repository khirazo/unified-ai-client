# Agent and Platform Compatibility

ACPBox's fake-agent tests validate its ACP client behavior without installing or authenticating a real agent. Passing those tests establishes ACPBox behavior on the tested runner; it does not establish compatibility with a particular agent release.

## ACPBox platform validation

The pull-request workflow is configured to run the non-integration suite and Ruff on `ubuntu-latest`, `macos-latest`, and `windows-latest`. Treat each platform as CI-verified only after its job passes; a configured matrix alone is not validation evidence.

| Environment | Evidence available as of 2026-11-29 | Qualification |
| --- | --- | --- |
| Windows, Python 3.11.16 | Full non-integration suite, Ruff, and Windows launcher/fake-agent checks passed locally. | Local Windows evidence; hosted Windows CI result must be checked in the workflow run. |
| WSL Ubuntu, Python 3.12.3 | Full non-integration suite, Ruff, Bash launcher/fake-agent checks, and Compose fake-agent smoke passed. | WSL/Linux compatibility evidence only; not native Linux validation. |
| Native Linux | Not run locally. | Awaiting the configured Ubuntu CI job. |
| Native macOS | Not run locally. | Awaiting the configured macOS CI job. |

The matrix uses GitHub-hosted `*-latest` labels, whose underlying images can change. Consult the relevant workflow run for the exact runner image and job result. The three POSIX permission tests are intentionally skipped on Windows because Windows `chmod` does not restrict directory writes; their POSIX behavior remains covered on POSIX runners.

## IBM Bob

| Product / CLI | Version | Environment | Observed behavior | Status |
| --- | --- | --- | --- | --- |
| IBM Bob Shell (`bob acp`) | 2.1.0 (`8afc0007b`) | Windows x64; Python 3.14.9, uv 0.12.5, ACP SDK 0.8.1; loopback gateway, one worker, isolated workspace, `agent` mode, `bob-auto` router alias, MCP and subagents disabled. | `/v1/models` exposed `bob-auto`; ACP advertised `agent`, `plan`, and `ask`, but no model or effort choices, as expected for Bob's internally routed profile: the alias identifies the router, not its undisclosed underlying model. Chat, Responses, and SSE requests succeeded; unknown model and effort returned `400`; disconnecting an SSE client was followed by a successful Chat request. In a non-streaming file-write request, Bob emitted `session/request_permission`: `deny` returned `cancelled` and left no file; `allow_once` selected the offered option and created only the requested empty file. | Limited live verification of the current text, selection, disconnect-recovery, and file-write permission paths on this exact Bob build and Windows environment. No response text was retained. Not release-qualified. |
| IBM Bob Shell (`bob acp`) | 2.1.0 | Same workstation; sandboxed and non-sandboxed runs. | A sandboxed probe could not write Bob's state database. The equivalent probe outside the sandbox and the HTTP smoke succeeded. | Environment permission boundary, not evidence of ACP incompatibility. |
| Other Bob versions or platforms | Not recorded | Not recorded | No evidence recorded. | Untested; do not infer support from an npm package name or from another version/platform. |

All Bob observations listed above were made in the same Windows x64 environment used for this checkout. The `bob` command resolves through a PowerShell shim; the version output is Bob Shell `2.1.0` (`8afc0007b`), without inferring a package identity from that shim. The live permission checks establish only the two configured decisions for one isolated file-write request through non-streaming Chat; they do not establish behavior for other tools or in SSE. The disconnect check does not cover timeout, child-exit, or authentication recovery. The tool-session interrupt closed the listener but left a uv-spawned Python process, which was explicitly terminated; clean shutdown through a normal interactive console remains to be verified. Fake-agent CI results must not be presented as real-Bob compatibility results. Additional release gates remain in the development checkpoint and are not part of the published repository.

## ACP SDK

`agent-client-protocol` is pinned to `0.8.1`, the SDK version currently covered by transport tests. Do not widen or upgrade the pin until the required compatibility behavior is validated and documented.
