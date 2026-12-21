# Agent Validation Runbook

## Purpose

This runbook separates deterministic development tests from optional live-agent evidence. It lets maintainers validate an ACP adapter and an OpenAI-compatible client without storing credentials, prompts, or agent output in project artifacts.

The non-integration test suite uses `MockRunner` or a fake stdio ACP agent. It does not require an installed agent, credentials, or an interactive browser; some tests use loopback HTTP. Live checks are manual release evidence, not a replacement for deterministic coverage.

## Validation layers

Run the layers in order and stop at the first failure:

| Layer | What it proves | Required isolation |
| --- | --- | --- |
| Fake-agent tests | Gateway request, error, lifecycle, and mapping behavior | Fake ACP subprocesses and loopback HTTP where needed; no real agent |
| Direct gateway smoke | ACPBox can start the selected ACP adapter, advertise capabilities, and complete one fixed text turn | Dedicated workspace, loopback port, one worker |
| Client E2E smoke | A specific client can use ACPBox with its own provider configuration | Separate client config and data directories |

A success in one layer does not prove another. A Cline direct-provider check, for example, does not prove Cline -> ACPBox -> ACP-agent routing.

## Shared safety rules

1. Use a dedicated, non-sensitive workspace and bind ACPBox to `127.0.0.1` with one worker.
2. Put every live-check YAML file, client config directory, client data directory, and sanitized log under a gitignored local validation directory. Never commit, copy into a handoff, or record credentials, access tokens, raw prompts, raw model output, or copied user configuration. A client data directory may persist conversation state itself; treat it as sensitive local state and remove it or retain it only under the local retention policy after verification.
3. Start the installed `acpbox` entrypoint with `ACPBOX_CONFIG_PATH`; the entrypoint does not parse a `--config` argument. The checkout launchers accept `-ConfigPath` (PowerShell) or `--config` (shell) and export the environment variable.
4. Call `GET /v1/models` before a prompt and use only an advertised model ID. Record only adapter/client versions, capability IDs, HTTP result, and cleanup result.
5. Stop the gateway process tree after the check and confirm that its loopback listener is gone.

## Model selection

`acp.router_model` is only for an ACP agent router that exposes no model configuration option. Do not set it for an agent that advertises a model selector: ACPBox rejects that combination as a router conflict.

An agent-specific model pin belongs in `acp.env`, not in `router_model`. For the validated Claude ACP profile, set `ANTHROPIC_MODEL` to the router-approved model and verify that the same model ID appears in `GET /v1/models`. This is Claude-specific evidence, not a universal ACP convention. If the expected model is absent, stop; do not substitute `default` merely to obtain a passing response.

## IBM Bob profile

For an operator-installed IBM Bob Shell, use `acp.command: [bob, acp]` and a router alias such as `acp.router_model: bob-auto`. Bob exposes internally routed modes rather than a selectable underlying model, so `bob-auto` identifies the gateway-visible router alias only. Verify that `GET /v1/models` advertises the configured alias before using it in the direct gateway smoke.

Authenticate and complete any Bob-controlled setup through Bob's own procedure before starting ACPBox. Do not add `--trust`, `--accept-license`, or `--auto-approve`, and do not record Bob credentials, license text, raw agent output, or state. If Bob cannot authenticate or start, stop the live check and record only the sanitized failure classification; do not infer ACPBox compatibility or incompatibility from that result. The platform- and build-specific evidence and its limits are recorded in [agent compatibility](agent-compatibility.md#ibm-bob).

## Direct gateway smoke

Create a temporary YAML profile with a dedicated workspace, `permission_policy: deny`, `127.0.0.1`, one worker, the adapter command, and any agent-specific model pin under `acp.env`. Start it through the environment:

```powershell
$env:ACPBOX_CONFIG_PATH = (Resolve-Path .\validation.yaml)
acpbox
```

Verify all of the following without retaining prompt or response text:

1. `GET /v1/models` includes the intended model ID.
2. A non-streaming `POST /v1/chat/completions` using that exact ID succeeds.
3. The fixed response matches an expected marker.
4. The listener and agent process tree are gone after shutdown.

If the same isolated profile only fails under a restricted sandbox, report that as an environment limitation rather than an ACPBox compatibility result.

## Cline E2E smoke

Use Cline's native `auth` command to create the isolated provider profile. Do not hand-edit `providers.json`: Cline can maintain provider state outside fields visible in a copied file.

```powershell
$clientConfig = <isolated-client-config>
$clientData = <isolated-client-data>
$clientToken = local-validation-placeholder

cline auth --provider openai-compatible `
  --apikey $clientToken `
  --modelid <advertised-model-id> `
  --baseurl http://127.0.0.1:<port>/v1 `
  --config $clientConfig `
  --data-dir $clientData
```

The placeholder is only acceptable for a loopback ACPBox profile that does not validate inbound bearer tokens. It is not an upstream provider credential and must never be reused outside the isolated test.

Run one tool-free fixed-text request with the same `--config`, `--data-dir`, `--provider openai-compatible`, and `--model` values. Prefer `--plan --json` so the smoke cannot make workspace changes. Require all of the following:

1. Cline exits with status zero and reports no agent error.
2. The fixed response marker is present.
3. ACPBox received the client request after the direct gateway smoke passed.

If Cline reports a missing OpenAI API key and ACPBox shows no chat request, recreate the isolated profile with `cline auth --data-dir`. Do not troubleshoot the ACP agent until Cline targets the loopback base URL.

## Failure classification

| Observation | Likely layer | Next action |
| --- | --- | --- |
| Gateway cannot start or `/v1/models` fails | Adapter, credentials, command, or sandbox | Inspect sanitized stage logs and confirm `ACPBOX_CONFIG_PATH` loaded the intended profile |
| Expected model is not advertised | Agent/router capability | Correct the agent-specific pin or router configuration; do not use `router_model` when a selector exists |
| Direct chat succeeds but Cline reaches no gateway chat request | Cline provider profile | Recreate the profile with `cline auth --data-dir` |
| Direct chat succeeds but Cline receives an ACP error | ACPBox request compatibility or client request shape | Compare supported endpoint features and retain only sanitized error codes |
| Only sandbox execution times out | Execution environment | Repeat under the approved normal environment and label the sandbox result separately |

## Evidence record

For every live smoke, record the date, operating system, client and adapter versions, agent command without secrets, selected model ID, endpoint type, status/result marker, and cleanup result. One fixed text turn does not establish output quality, tool compatibility, streaming, permissions, model-catalog stability, or compatibility with other client/agent versions.
