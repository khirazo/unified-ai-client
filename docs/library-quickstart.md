# Library quickstart

[日本語版](library-quickstart.ja.md)

The `unified_ai_client` package provides asynchronous adapters for OpenAI-compatible Chat Completions and Text Completions APIs, ACP agents, and Sign in with ChatGPT (SIWC).

Applications can either manage their own settings and pass selected values to provider constructors, or reuse the library's optional TOML profile loader and client factory. The profile API is available from `unified_ai_client`; it does not require importing or launching the CLI.

## Install

The following commands install the repository checkout for development. They do not add the library to a separate application:

```bash
uv sync
```

Install the optional SIWC credential and token-validation dependencies when using SIWC:

```bash
uv sync --extra siwc
```

## Install in a consuming application

Add this project as a dependency in the consuming application's own `pyproject.toml` and lockfile. The installation source depends on the stage of development.

For local development when both projects are available on the same machine, add an editable path dependency:

```bash
uv add --editable /path/to/unified-ai-client
```

On Windows, use the path to the checkout, for example:

```powershell
uv add --editable "D:\workspace\unified-ai-client"
```

After the GitHub repository is public, an application can use a tagged source release. Replace the example tag with a tag that actually exists in the repository:

```bash
uv add git+https://github.com/khirazo/unified-ai-client --tag v0.1.0
```

Pinning a tag keeps the application's dependency tied to a specific source release. Use the optional `siwc` dependency extra if the consuming application uses Sign in with ChatGPT. For a local checkout, include the extra in the path:

```powershell
uv add --editable "D:\workspace\unified-ai-client[siwc]"
```

The core package does not require these optional dependencies for OpenAI-compatible or ACP use.

Once installed, import `unified_ai_client` in application code. The command-line interface is a separate convenience for validating profiles and is not required by library consumers.

## Validate a configured backend from the command line

The optional validation CLI reads non-secret profiles from TOML. Copy [`unified-ai-client.example.toml`](../unified-ai-client.example.toml) to `unified-ai-client.toml`, then edit the provider command, model, and endpoint. Profile-relative ACP `cwd` paths resolve from the TOML file's directory.

```bash
uv sync --extra siwc
uv run unified-ai-client ask --config unified-ai-client.toml --profile local --prompt "Reply with a short greeting."
uv run unified-ai-client ask --config unified-ai-client.toml --profile codex --prompt "Summarize this workspace." --stream
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "Write a short greeting:"
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "Write a short greeting:" --stream
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "<application prompt>" --stream --max-tokens 128 --stop "<application stop sequence>"
uv run unified-ai-client worker --config unified-ai-client.toml --profile codex --prompt "First independent request." --prompt "Second independent request."
uv run unified-ai-client list models --config unified-ai-client.toml --profile codex
uv run --extra siwc unified-ai-client list efforts --config unified-ai-client.toml --profile chatgpt
```

Use `complete` to manually exercise an OpenAI-compatible `/completions` endpoint with a raw prompt. `--temperature`, `--max-tokens`, and repeatable `--stop` options map to the corresponding request controls. For a specialized model, pass the exact prompt and stop sequences used by the consuming application; the CLI does not add model-specific prompt formatting. Use `worker` with an ACP profile and multiple `--prompt` values to run fresh sessions over one reused process and connection. This checks that the selected agent can handle sequential worker operations; it does not claim compatibility for other agents or operating systems.

OpenAI-compatible API keys stay in environment variables; set the variable named by `api_key_env`. SIWC opens the system browser the first time its profile is used and stores tokens in the supported OS credential manager. The CLI prints response text to stdout and safe errors to stderr. It does not enable application tool calls.

If an OpenAI-compatible request returns HTTP 400, the error suggests checking the configured model ID against the endpoint's `list models` results and reviewing request options. Provider error bodies are not printed because they may contain sensitive request details.

Applications can use the same profile API directly:

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.config import create_client, load_profile


async def use_profile() -> None:
    profile = load_profile("unified-ai-client.toml", "local")
    request = GenerationRequest(profile.model, (Message("user", "Say hello."),), effort=profile.effort)
    async with await create_client(profile) as client:
        response = await client.generate(request)
        print(response.text)
```

`load_profiles(path)` loads all named profiles as a dictionary keyed by profile name. `load_profile(path, name)` loads one profile. The returned `BackendProfile` contains validated non-secret settings; API key values still come from the named environment variable, and SIWC credentials stay in the OS credential manager. When an ACP profile omits `cwd`, the factory uses and creates `.unified-ai-client-workspace` next to the TOML file. The profile API creates the adapter, but the application still creates each `GenerationRequest`, using `profile.model` and optionally `profile.effort` as shown above.

If the application owns its settings, pass only the chosen values into a constructor instead. This avoids making the library's TOML schema part of the application's configuration contract:

```python
client = OpenAICompatibleClient(
    app_settings.endpoint,
    api_key=app_settings.api_key,
    timeout_seconds=app_settings.request_timeout,
)
async with client:
    response = await client.generate(
        GenerationRequest(app_settings.model, (Message("user", "Say hello."),))
    )
```

ACP profiles may set `mode`, `effort`, `router_model`, `permission_policy`, and an `env` mapping. `permission_policy` accepts `"deny"` (the default) or `"allow_once"`. The adapter checks each selected session value against the agent's options before prompting. `router_model` is only valid when the agent advertises no selectable model; the request model must equal that alias. Keep secrets in the inherited process environment instead of TOML `env` values.

Provider adapters expose async `list_models()`, `list_efforts()`, and `list_modes()` methods where the provider has that information. OpenAI-compatible and SIWC expose their model catalogs; ACP options come from an initialized session. Each method returns immutable tuples. `OpenAICompatibleModel` has `model_id` and optional `owned_by`; `SIWCModel` has `slug` and `display_name`; ACP returns `AcpOption` values with `value`, `display_name`, optional `description`, and optional group metadata. SIWC effort values are static candidates, so a model may reject a listed value. OpenAI-compatible `list_efforts()` remains unsupported for generic capability discovery; use `list_effort_candidates()` for LM Studio values or fallback suggestions. Client-level ACP discovery uses a temporary process; worker-level discovery reuses the worker process and connection while opening an isolated session. When the ACP client has a configured mode, both discovery methods apply and confirm it before returning selectors because a mode can change the available models or efforts.

OpenAI-compatible clients also expose `list_effort_candidates(model_id)`. It first reads LM Studio's native `/api/v1/models` catalog and returns that model's `capabilities.reasoning.allowed_options` with source `lm_studio`. If the native endpoint is unavailable, malformed, or has no reasoning metadata for the model, it returns the common values `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, and `max` with source `fallback`. Fallback values are suggestions, not a model capability claim.

```python
from unified_ai_client.providers import AcpClient, OpenAICompatibleClient, SIWCResponsesClient

async with OpenAICompatibleClient("http://localhost:1234/v1") as client:
    models = await client.list_models()
    model_ids = [item.model_id for item in models]
    candidates = await client.list_effort_candidates(model_ids[0])
    print(candidates.source, candidates.values)

async with AcpClient(["agent-command", "acp"], cwd=".") as client:
    options = await client.discover()
    model_choices = options.models or ()
    mode_choices = options.modes or ()
    effort_choices = options.efforts or ()

# SIWC uses the same authenticator passed to SIWCResponsesClient.
async with SIWCResponsesClient(auth) as client:
    account_models = await client.list_models()
    effort_candidates = await client.list_efforts()
```

To send an OpenAI-compatible chat effort, configure the endpoint's request field explicitly. The adapter sends the selected value without changing it; model or endpoint rejection is returned as a provider error.

```python
async with OpenAICompatibleClient(
    "http://localhost:1234/v1",
    effort_field="reasoning_effort",
) as client:
    response = await client.generate(
        GenerationRequest("model-id", (Message("user", "Say hello."),), effort="high")
    )
```

In the compatibility projection, `None` means the agent did not report that category; an empty tuple can represent a reported selector with no choices. `list_models()`, `list_modes()`, or `list_efforts()` raises `UnsupportedFeatureError` only when the category is absent. A client created by `create_client(profile)` exposes the same `list_models()`, `list_efforts()`, and `list_modes()` methods through the `ProviderClient` protocol. The item types remain provider-specific as shown above; use the profile's `provider` value or `isinstance()` checks when the application needs fields such as `model_id` or `display_name`.

`AcpDiscovery.models`, `.modes`, and `.efforts` keep their existing compatibility projection. `.selectors` adds detailed ACP metadata: category, source (`CONFIG_OPTION`, legacy mode/model, or router alias), ACP `config_id`, selector and choice descriptions, ordered choices, optional choice group IDs/names, reported current value, and availability. An `UNREPORTED` category differs from an advertised selector with an empty `options` tuple. Unknown config categories are retained. The adapter never treats the first choice as current. Existing constructors and list methods remain valid.

```python
async with AcpClient(["agent-command", "acp"], cwd=".") as client:
    discovery = await client.discover()
    for selector in discovery.selectors:
        print(selector.category, selector.source, selector.config_id)
        print(selector.availability, selector.current_value, selector.current_value_reported)
        for choice in selector.options:
            print(choice.value, choice.display_name, choice.description)
```

`create_client(profile)` is typed as the common `ProviderClient` surface. Narrow to a concrete adapter before using provider-specific methods such as `open_worker()` or `complete_text()`:

```python
from unified_ai_client import GenerationRequest, Message, TextCompletionRequest
from unified_ai_client.providers import AcpClient, OpenAICompatibleClient

adapter = await create_client(profile)
if isinstance(adapter, AcpClient):
    request = GenerationRequest(profile.model, (Message("user", "Say hello."),))
    async with adapter:
        async with adapter.open_worker() as worker:
            options = await worker.discover()
            response = await worker.generate(request)
elif isinstance(adapter, OpenAICompatibleClient):
    text_request = TextCompletionRequest(profile.model, "Write a short greeting:")
    async with adapter:
        response = await adapter.complete_text(text_request)
```

`AcpWorker.discover()` returns the same `AcpDiscovery` shape as `AcpClient.discover()` and runs under the worker's operation lock. Discovery, generation, and streaming each use a new ACP session on that worker's persistent process and connection. If a worker operation times out, is cancelled, or fails at the transport layer, the worker closes and cannot be reused. Closing the parent client also cancels and collects an active worker operation before closing its process tree.

`AcpWorker.generate()` can forward every ACP `session/update` notification to an operation-local async observer. `AcpSessionUpdate` is exported from `unified_ai_client.providers` and contains the originating `session_id` and a JSON-safe snapshot of the complete update payload. The library preserves unknown update kinds and does not summarize or filter them. Ordinary observer exceptions are ignored without changing the response or worker state. If the observer cancels itself, the operation is cancelled and the worker is closed after cleanup. Observer time is part of the operation timeout.

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import AcpSessionUpdate, AcpClient


async def observe_update(event: AcpSessionUpdate) -> None:
    print(event.session_id, event.update)


request = GenerationRequest("your-model", (Message("user", "Work on this request."),))
async with AcpClient(["agent-command", "acp"], cwd=".") as client:
    async with client.open_worker() as worker:
        response = await worker.generate(
            request,
            session_update_observer=observe_update,
            observer_context="request-42",
        )
```

`AcpWorker.stream()` yields `AcpSessionUpdate` in the same ordered event stream as `TextDelta` and `GenerationCompleted`. An `agent_message_chunk` produces its `AcpSessionUpdate` followed by the matching `TextDelta`. The stream uses bounded backpressure; a slow consumer counts toward the operation timeout. If the consumer closes or cancels the generator, the prompt and update tasks are cancelled and collected, and the worker is closed when the interrupted session is no longer safe to reuse. No failed operation is automatically retried. Discovery updates remain separate.

The additions are optional at call sites: existing `generate(request)` and `stream(request)` calls remain valid. Existing consumers that handle `TextDelta` and `GenerationCompleted` can ignore the new event type; consumers that inspect every event should add an `AcpSessionUpdate` branch. `observer_context` is a non-secret correlation string, is not logged, and overrides the client-level permission observer context for that operation. When omitted, the client-level default is used.

`AcpClient` accepts `stderr_mode=AcpStderrMode.INHERIT`, `.PIPE`, or `.DEVNULL`. `INHERIT` forwards raw child stderr to the parent process. `PIPE` drains and discards stderr without retaining it. `DEVNULL` discards it at process creation. The library default remains `DEVNULL`; applications that already expose an stderr setting should pass it explicitly.

## Generate a response

```python
import asyncio

from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import OpenAICompatibleClient


async def main() -> None:
    request = GenerationRequest(
        model="your-model",
        messages=(Message("user", "Reply with a short greeting."),),
    )
    async with OpenAICompatibleClient(
        "http://localhost:1234/v1",
        api_key=None,
    ) as client:
        response = await client.generate(request)
        print(response.text)


asyncio.run(main())
```

Use an API key only when the endpoint requires one. The adapter does not log the key or include provider response bodies in its errors.

Chat Completions requests may set typed `temperature`, `max_tokens`, and `stop` controls. Values are forwarded only by the OpenAI-compatible adapter; ACP and SIWC reject these controls explicitly. Endpoint-specific limits remain the endpoint's responsibility.

## Use the OpenAI-compatible Text Completions API

Text Completions accepts one raw prompt and uses `/completions`. It does not build or transform an application-specific prompt.

```python
from unified_ai_client import TextCompletionRequest
from unified_ai_client.providers import OpenAICompatibleClient

async with OpenAICompatibleClient("http://localhost:1234/v1") as client:
    response = await client.complete_text(
        TextCompletionRequest(
            model="your-model",
            prompt="Write a short greeting:",
            temperature=0.2,
            max_tokens=64,
            stop=("\n",),
        )
    )
    print(response.text)
```

Use `client.stream_text(request)` for streamed raw-prompt completions. It yields the same `TextDelta` and `GenerationCompleted` events as Chat Completions. Prompt construction, language mapping, and model-specific stop-token selection or output filtering belong to the application.

## Stream text

```python
from unified_ai_client import GenerationCompleted, GenerationRequest, Message, TextDelta

request = GenerationRequest(
    model="your-model",
    messages=(Message("user", "Count from one to three."),),
)

async for event in client.stream(request):
    if isinstance(event, TextDelta):
        print(event.text, end="", flush=True)
    elif isinstance(event, GenerationCompleted):
        print(f"\nFinished: {event.finish_reason}")
```

Close the stream by leaving the `async for` loop; the adapter releases its HTTP response or ACP subprocess. Close the client with its async context manager or `await client.aclose()`.

## Generate through an ACP agent

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import AcpClient, AcpPermissionPolicy

request = GenerationRequest(
    model="model-id-advertised-by-the-agent",
    messages=(Message("user", "Reply with a short greeting."),),
)

async with AcpClient(
    ["agent-command", "acp"],
    cwd=".",
    permission_policy=AcpPermissionPolicy.ALLOW_ONCE,
) as client:
    response = await client.generate(request)
```

The requested model must be advertised by the ACP agent. The adapter starts one agent process and one session per `generate()` or `stream()` call; bounded JSON Schema repairs use additional prompt turns in that same session. On Windows, a Job Object terminates the agent and its descendants when the request ends. Agent permission requests are denied by default. Pass `permission_policy=AcpPermissionPolicy.ALLOW_ONCE` to select an agent-advertised `allow_once` option; if none is available, the request is cancelled. This policy applies to ACP agent permissions, not application tool calls. ACP streaming is available for unconstrained text requests; JSON Schema-constrained streaming and tool-enabled streaming are not supported.

Applications that manage their own worker pool can reuse one ACP process and connection while keeping each operation isolated in a new ACP session:

```python
async with AcpClient(["agent-command", "acp"], cwd=".") as client:
    async with client.open_worker() as worker:
        first = await worker.generate(
            GenerationRequest("model-id", (Message("user", "First request."),))
        )
        second = await worker.generate(
            GenerationRequest("model-id", (Message("user", "Independent request."),))
        )
```

Each worker serializes operations. The application owns worker instances and any pool or lease policy. A timeout, cancellation, or ACP transport failure closes the worker because its connection may no longer be safe to reuse. Closing the parent `AcpClient` also closes every worker it created. Each worker operation still creates a fresh session; it does not preserve ACP conversation state.

`AcpClient` accepts an optional async `permission_observer(event)` and optional string `permission_observer_context`. The observer receives one redacted `AcpPermissionDecision` after each permission policy decision, including its policy, `CANCELLED`/`SELECTED` outcome, selected option kind, and caller context. It does not receive tool name, arguments, option ID, session ID, or raw ACP payload. Observer errors and observer self-cancellation do not change the fail-closed permission response. The observer is awaited before ACP receives the response, so its latency counts toward the operation timeout; callbacks are observed in ACP dispatch order within an operation, with no ordering guarantee across workers. Omitting the observer keeps the existing default behavior.

```python
from unified_ai_client.providers import AcpClient, AcpPermissionDecision

async def record_permission(event: AcpPermissionDecision) -> None:
    await diagnostics.record(
        context=event.observer_context,
        policy=event.policy.value,
        outcome=event.outcome.value,
        option_kind=event.option_kind,
    )

client = AcpClient(
    ["agent-command", "acp"],
    cwd=".",
    permission_observer=record_permission,
    permission_observer_context="request-42/runner-3",
)
```

ACP failures expose `AcpErrorCode` on `AcpProviderError`, `AcpAuthenticationError`, `AcpUnsupportedFeatureError`, or `AcpConfigurationError`. These remain subclasses of the existing generic exceptions, so existing catches continue to work. `AcpProviderError.worker_disposition` is `CLOSED` for transport/protocol/agent failures and `REUSABLE` is reported for a worker whose operation failed during local selector validation. Use the code for machine decisions rather than matching message text. `asyncio.CancelledError` remains cancellation and has no ACP error code. ACP error codes do not define HTTP status codes.

## Sign in with ChatGPT

Install the optional credential and token-validation dependencies:

```bash
uv sync --extra siwc
```

Create one authenticator for the consuming application. `app_id` must stay stable for that application, and `app_name` is shown during first-time registration. The authenticator opens the system browser and stores credentials in a supported OS credential manager.

```python
import asyncio

from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import SIWCAuthenticator, SIWCResponsesClient


async def main() -> None:
    auth = SIWCAuthenticator(
        app_id="com.example.translation-tool",
        app_name="Translation Tool",
    )
    account = await auth.status()
    if account is None:
        account = await auth.login()
        print(f"Signed in as {account.email or 'ChatGPT account'}")

    async with SIWCResponsesClient(auth) as client:
        response = await client.generate(
            GenerationRequest(
                model="model-slug-from-account-catalog",
                messages=(Message("user", "Reply with a short greeting."),),
            )
        )
        print(response.text)


asyncio.run(main())
```

Call `await auth.logout()` to attempt remote refresh-token revocation and clear the local account tokens. Its boolean result reports whether remote revocation was confirmed. The SIWC adapter only connects to OpenAI's public Responses API. Text generation sends `store: false` and `stream: true`, and checks for explicit response completion. Application tool calls also use `stream: true` and parse the completed Responses event before returning the tool call with local argument validation. Strict JSON Schema requests are validated locally and may be retried a bounded number of times. Schema-constrained streaming and the library's streaming tool-call interface are unsupported.

For unsuccessful SIWC Responses requests, provider errors include the HTTP status and safe error metadata (`type`, `code`, and `param`) when supplied. If metadata is absent, the error reports only the content type, JSON response shape, and allowlisted field names. The provider's free-form error message and response body are omitted.

For local troubleshooting, set `UNIFIED_AI_CLIENT_SIWC_ERROR_LOG` to a file path before making a request. Failed SIWC responses are appended as JSON Lines with the operation, status, content type, request ID, and raw response body. Request headers and request bodies are never written. Review the file before sharing it because provider error text can contain request-specific information. If the log cannot be written, the original provider error is still returned.

## Handle an application tool call

```python
from unified_ai_client import GenerationRequest, Message, ToolDefinition

request = GenerationRequest(
    model="model-id-advertised-by-the-agent",
    messages=(Message("user", "Look up the current project title."),),
    tools=(
        ToolDefinition(
            "lookup_title",
            {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
                "additionalProperties": False,
            },
        ),
    ),
)

response = await client.generate(request)
if response.tool_calls:
    call = response.tool_calls[0]
    result_text = await application_lookup(call.arguments)
    follow_up = GenerationRequest(
        model=request.model,
        tools=request.tools,
        messages=request.messages
        + (
            Message("assistant", None, tool_calls=(call,)),
            Message("tool", result_text, tool_call_id=call.id),
        ),
    )
    response = await client.generate(follow_up)
```

The library validates the returned tool name and arguments against the supplied schema. The application executes the tool and sends its result in a matching `tool` message. ACP uses a prompt-mediated format; OpenAI-compatible Chat Completions and SIWC Responses use their native function tool formats. All three currently support at most one tool call per response, and tool calls are not supported in streaming mode.

## Request strict JSON Schema output

```python
from unified_ai_client import GenerationRequest, JsonSchemaFormat, Message

request = GenerationRequest(
    model="your-model",
    messages=(Message("user", "Return two short labels."),),
    json_schema=JsonSchemaFormat(
        name="labels",
        schema={
            "type": "object",
            "properties": {"items": {"type": "array", "items": {"type": "string"}}},
            "required": ["items"],
            "additionalProperties": False,
        },
    ),
)
```

The adapter sends the schema in the endpoint's strict `response_format` field, then checks that the returned text parses as JSON and satisfies the schema locally. The provider and selected model must support that schema. The library does not validate application-specific business rules in the returned text. Schema-constrained requests are non-streaming in this initial adapter.

If a provider still returns invalid structured output, the adapter retries with the previous output and concise validation feedback. The default allows two retries (three total attempts); configure `json_schema_max_retries` on `OpenAICompatibleClient` from 0 to 10. Invalid output from intermediate attempts is not returned to the caller.

## Current limits

- The adapter accepts text messages and returns text.
- OpenAI-compatible application tool calls require a supporting endpoint and model. The adapter supports one non-streaming call per response, validates its arguments locally, and rejects multiple returned calls. Tool-enabled streaming is unsupported.
- SIWC application tool calls require a model that supports function tools. The adapter supports one non-streaming call per response and validates its arguments locally. Tool-enabled streaming is unsupported.
- The base URL must be an absolute HTTP or HTTPS URL and is extended with `/chat/completions`.
- SIWC supports one local account per app ID. A supported Windows, macOS, or Linux credential manager is required; there is no plaintext fallback. Real account flows have not yet been verified on each operating system.

## Public API and errors

Import provider-neutral value types and errors from `unified_ai_client`. Import concrete clients and discovery result types from `unified_ai_client.providers`. Import `BackendProfile`, `ProviderClient`, `load_profile()`, `load_profiles()`, and `create_client()` from `unified_ai_client.config`.

`GenerationRequest` contains a non-empty `model`, a tuple of `Message` values, and optional `json_schema`, `tools`, `tool_choice`, and `effort`. `generate()` returns `GenerationResponse` with `text`, `finish_reason`, and optional `tool_calls`. `stream()` yields `TextDelta` values followed by `GenerationCompleted` on successful completion. Providers may reject a request before sending it when the requested feature is unsupported.

Catch the public exceptions at the boundary appropriate for the application:

| Exception | Meaning |
| --- | --- |
| `ConfigurationError` | Invalid profile, constructor setting, or request value |
| `AuthenticationError` | Provider or ACP agent requires valid authentication |
| `UnsupportedFeatureError` | The selected adapter does not implement the requested feature or discovery category |
| `ProviderRefusalError` | The provider refused the request |
| `ProviderError` | Provider communication or response failure; `status_code` may be set |
| `StructuredOutputValidationError` | JSON output failed local schema validation after bounded attempts; includes `issues` and `attempts` |

All above derive from `ClientError`. Error messages are designed to avoid exposing credential values or raw provider response bodies. Applications should still avoid logging prompts, outputs, or user account data unless their own privacy policy allows it.

ACP-specific subclasses retain these catch relationships and add stable machine-readable fields: `AcpAuthenticationError.code`, and `.code` plus `.worker_disposition` on `AcpProviderError`, `AcpUnsupportedFeatureError`, and `AcpConfigurationError`. The codes include `AUTHENTICATION_REQUIRED`, `TIMEOUT`, `TRANSPORT_CLOSED`, `INVALID_RESPONSE`, `AGENT_REJECTED`, selector-specific unavailable codes, `SELECTION_UNCONFIRMED`, `CONFIGURATION_CONFLICT`, and `UNSUPPORTED_FEATURE`. `CLOSED` means an `AcpWorker` was closed or a per-call operation ended; `REUSABLE` means local selector validation failed before the connection was changed. A setter rejection or missing confirmation is `CLOSED`. Use generic parent catches or these ACP subclasses as needed; other providers keep their existing error contract.

Client-owned HTTP and ACP resources are closed by `async with`. An injected `httpx.AsyncClient` stays owned by the caller. Applications should cancel a running request task when the user cancels work, then leave the client context so cleanup can complete. `aclose()` is available when a context manager does not fit the application's lifecycle.
