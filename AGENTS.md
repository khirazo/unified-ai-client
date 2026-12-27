# Unified AI Client - Agent Brief

Unified AI Client is an embeddable asynchronous Python library for OpenAI-compatible APIs, ACP agents, and Sign in with ChatGPT (SIWC). The package import name is `unified_ai_client`. The former `acpbox` HTTP gateway is deprecated and is being retired; the independent `llm-via-acp` repository remains the gateway product.

If `AGENTS.local.md` exists, read it for environment-specific instructions. It is local and gitignored.

## Repository Map

- `src/unified_ai_client/` - public models, errors, and provider adapters.
- `acpbox/` - deprecated gateway source retained temporarily while reusable ACP and client-tool code is assessed and extracted.
- `tests/` - existing legacy gateway tests. New library tests belong under `tests/unit/` and provider-specific test modules while the project transitions.
- `docs/library-quickstart.md` - current library API and implemented features.
- `docs/` gateway specifications - historical operator and API documentation for the deprecated gateway.
- `.local/` - private design documents and checkpoints, separately versioned.

## Commands

```powershell
# Install project and development dependencies
uv sync --locked --extra dev

# Run the non-integration test suite
uv run --locked -- pytest tests/ -v -m "not integration"

# Lint
uv run --locked -- ruff check .
```

## Project Rules

- **BDD/TDD.** Start new behavior and bug fixes with a test for an observable outcome. Run focused checks and the full non-integration suite before reporting behavior complete.
- **Provider-neutral core.** Keep common request, response, event, and error types independent from provider I/O. Provider adapters own protocol translation, authentication, cancellation, and resources. The active library must not import the legacy `acpbox` gateway.
- **Explicit capability gaps.** Do not silently discard unsupported options or downgrade strict structured-output requests. Report unsupported or unverified capabilities clearly.
- **Tool boundary.** The application owns tool execution. Initial tool-call support is ACP-only; the OpenAI-compatible adapter must reject tool-enabled requests until native support is designed and implemented. ACP agent tools and permission requests are distinct from application tool calls.
- **SIWC boundary.** Keep Sign in with ChatGPT authentication and Responses access in the SIWC adapter. Never expose tokens or account data through repr output, logs, exceptions, or documentation.
- **No live services in unit tests.** Use fake HTTP transports and fake ACP subprocesses. Keep real agents, OAuth accounts, API keys, and external network calls out of normal automated tests.
- **Platform claims need evidence.** Target Windows, Linux, and macOS where practical. Record actual OS and agent-version validation separately; do not infer compatibility from fake tests.
- **Docs with behavior.** Update library docs with public API or provider behavior changes. Mark inherited gateway documentation as legacy until its code is removed.
- **Language.** Write source, source comments, public docs, and Git-related text in English. Write design and checkpoint documents under `.local/` in Japanese.
- **No secrets** in the repository; credentials belong in an OS-protected credential store or process environment as appropriate.
- **Publishing is manual and separately approved.** Do not publish tags or packages as part of ordinary changes. Define and approve a manual procedure before any release.

## Architecture

- Keep provider-neutral requests, responses, stream events, and errors in `src/unified_ai_client/` independent of provider I/O.
- Keep provider implementations under `src/unified_ai_client/providers/`; share only behavior that is genuinely common across providers.
- Reject unsupported required features before sending a request whenever possible. Preserve provider differences in explicit capability behavior rather than implying identical semantics.
- Initial strict JSON Schema support belongs in OpenAI-compatible APIs, SIWC, and ACP. Every adapter validates structured JSON locally before reporting success. OpenAI-compatible APIs and SIWC also use provider-native constraints; ACP uses an explicitly detected and tested native capability when available, otherwise it may request bounded repairs after local validation fails. Intermediate invalid attempts must not reach the caller. Application-specific schemas and business validation stay in consuming applications.
- The library reports application tool calls and accepts their results; it never executes application functions. Initial support reuses the ACP implementation. OpenAI-compatible API tool calling is out of scope and must fail explicitly when requested.
- Do not conflate ACP agent-native tool activity or `session/request_permission` with application tool calls. Do not silently approve ACP permission requests.
- Keep direct SIWC access separate from OpenAI-compatible API-key access. Authentication and credential lifecycle belong to their adapter boundary.
- Retire gateway-only code in small, reviewed units. Before removing an ACP or tool component, identify reusable behavior, imports, tests, and licensing/provenance needs. The old gateway can be recovered from Git history or the independent `llm-via-acp` repository; the new library does not preserve its HTTP contract.

## Python and asynchronous I/O

- Target Python 3.11 or newer and type all public functions and methods.
- Use asynchronous provider methods. Do not block an active event loop with synchronous network, subprocess, browser, or credential-store operations.
- Client-owned resources close with the client context manager. Injected resources remain owned by the caller.
- Keep API credentials out of repr output, logs, exceptions, documentation, and checked-in configuration.
- Use specific public exceptions for invalid configuration, authentication, provider failures, refusals, and unsupported features.

## Tests and checks

- Use fake HTTP transports, fake credential stores, and fake ACP subprocesses. Unit tests do not use real agents, accounts, API keys, or external networks.
- Keep library unit tests under `tests/unit/`, with provider behavior in dedicated test modules. Retire gateway tests with the gateway code they cover and preserve or replace tests for extracted library behavior.
- For behavior changes, check the lockfile, run relevant focused tests and the full non-integration suite, and run Ruff before reporting behavior complete.
- Test resource cleanup, cancellation, malformed provider responses, and unsupported features at the layer that owns them.
- Do not treat a fake agent result as proof of compatibility with Codex, Claude, or IBM Bob. Record native OS and agent-version evidence separately.

## Documentation and release

- Update `docs/library-quickstart.md` and relevant library documentation with public behavior changes.
- Keep docs under `.local/` in Japanese. Keep source, source comments, agent instructions, public documentation, and Git-related text in English.
- Keep retired gateway documentation clearly labeled as legacy until its implementation is removed.
- Publishing and release procedures remain manual and require separate approval.
