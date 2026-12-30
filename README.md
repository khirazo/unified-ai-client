# Unified AI Client

[日本語版](README.ja.md)

Unified AI Client is an embeddable asynchronous Python library for calling OpenAI-compatible Chat Completions and Text Completions APIs, Agent Client Protocol (ACP) agents, and the OpenAI Responses API with Sign in with ChatGPT (SIWC) credentials.

The package import name is `unified_ai_client`. Applications can own their configuration and construct an adapter directly, or pass a TOML profile to the library's profile loader and client factory. The validation CLI uses the same profile API; applications do not need to invoke the CLI.

## Install

Python 3.11 or newer is required. From a source checkout:

```bash
uv sync
```

Install the SIWC credential storage and token-validation dependencies when using that provider:

```bash
uv sync --extra siwc
```

The commands above install this repository for development. A consuming application should add the library as a dependency in the application's own project. During local development, use an editable path dependency:

```bash
uv add --editable /path/to/unified-ai-client
```

After the repository is public and a version tag is available, an application can install that tagged source directly:

```bash
uv add git+https://github.com/khirazo/unified-ai-client --tag v0.1.0
```

Use the `[siwc]` extra when an application uses SIWC. See the [library quickstart](docs/library-quickstart.md#install-in-a-consuming-application) for the full installation steps.

## First request

```python
import asyncio

from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import OpenAICompatibleClient


async def main() -> None:
    request = GenerationRequest(
        model="your-model",
        messages=(Message("user", "Give me a one sentence greeting."),),
    )
    async with OpenAICompatibleClient("http://localhost:1234/v1") as client:
        response = await client.generate(request)
        print(response.text)


asyncio.run(main())
```

## Application interfaces

The public request and response types are exported from `unified_ai_client`: `Message`, `GenerationRequest`, `GenerationResponse`, `TextDelta`, `GenerationCompleted`, `JsonSchemaFormat`, `ToolDefinition`, and `ToolCall`. Adapters provide async `generate()` and `stream()` methods and support `async with` for resource cleanup.

Choose one of two configuration paths:

- **Application-managed settings:** instantiate `OpenAICompatibleClient`, `AcpClient`, or `SIWCResponsesClient` directly and pass the values your application manages.
- **Library-managed TOML profiles:** use `load_profile()` or `load_profiles()` and `create_client()` from `unified_ai_client.config`. This supports the same non-secret profile settings used by the CLI. Credentials remain in environment variables or the OS credential manager.

The [library quickstart](docs/library-quickstart.md) documents both paths, generation and streaming, discovery of models/efforts/modes, structured output, application tool calls, authentication, errors, and provider limits. The [`unified-ai-client.example.toml`](unified-ai-client.example.toml) file shows all provider profile shapes. A [Japanese quickstart](docs/library-quickstart.ja.md) is also available.

## Provider coverage

| Provider | Generation | Streaming | Model discovery | Effort and mode discovery | Application tool calls |
| --- | --- | --- | --- | --- | --- |
| OpenAI-compatible Chat and Text Completions | Yes | Yes | Endpoint `/models` route | LM Studio candidates or common fallback for Chat; effort field must be configured. Modes unsupported. | Chat only; non-streaming, one call per response |
| ACP agent | Yes | Text requests | Session options | Session options | Yes; application executes tools |
| SIWC Responses | Yes | Yes | Account-visible models | Known effort candidates; modes unsupported | Yes; non-streaming, one call per response |

Provider features differ. Unsupported features raise `UnsupportedFeatureError`; discovery results do not guarantee that every listed option works for every model. Strict JSON Schema output is validated locally. See the quickstart for details and current constraints.

## Validation CLI

The `unified-ai-client` command is a convenience for validating profiles and provider behavior. It is not required by applications.

```bash
uv run unified-ai-client ask --config unified-ai-client.toml --profile local --prompt "Say hello."
uv run unified-ai-client list models --config unified-ai-client.toml --profile local
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "Write a greeting:"
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "<application prompt>" --stream --max-tokens 128 --stop "<application stop sequence>"
uv run unified-ai-client worker --config unified-ai-client.toml --profile codex --prompt "First independent request." --prompt "Second independent request."
```

`complete` exercises the OpenAI-compatible raw-prompt `/completions` API; it accepts `--temperature`, `--max-tokens`, and repeatable `--stop` controls. Specialized models may require the prompt format used by the consuming application. `worker` runs each prompt in a fresh ACP session while reusing one process and connection, so it can be used to check an agent's worker compatibility.

Start from [`unified-ai-client.example.toml`](unified-ai-client.example.toml). Put API keys in the environment variable named by `api_key_env`, not in TOML.

## Development

```bash
uv sync --locked --extra dev
uv run --locked -- pytest tests/ -v -m "not integration"
uv run --locked -- ruff check .
```

Publishing is a separate manual process and is not performed by normal development commands. See [LICENSE](LICENSE) for the project license.
## Acknowledgments

Unified AI Client's ACP support continues the development history of ACPBox. Some ACP implementation code was adapted from ACPBox and remains under the MIT License; the former gateway implementation has been removed. ACPBox exposed tool activity reported by the ACP agent through ACP updates, but did not support calls to tools supplied by the client. Unified AI Client added client-side tool calls using a prompt-mediated format.

The prompt-based approach used to represent ACP tool calls was informed by the ACP integration in [Hermes Agent](https://github.com/NousResearch/hermes-agent/tree/90f5ed2c426c6eb41f8975d243e4f697033ee760), especially `agent/acp_openai_bridge.py` and `agent/acp_client.py`. Hermes Agent was a design reference; no Hermes Agent source code was imported into this repository.

See [source provenance](docs/source-provenance.md) for details.
