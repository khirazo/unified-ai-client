# Library quickstart

The initial `unified_ai_client` package provides an asynchronous OpenAI-compatible Chat Completions adapter.

## Install for development

```bash
uv sync
```

The package metadata is being converted from the inherited gateway. The repository-local environment exposes the source package for development.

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
from unified_ai_client.providers import AcpClient

request = GenerationRequest(
    model="model-id-advertised-by-the-agent",
    messages=(Message("user", "Reply with a short greeting."),),
)

async with AcpClient(
    ["agent-command", "acp"],
    cwd=".",
) as client:
    response = await client.generate(request)
```

The requested model must be advertised by the ACP agent. The adapter starts one agent process and one session per `generate()` or `stream()` call; bounded JSON Schema repairs use additional prompt turns in that same session. On Windows, a Job Object terminates the agent and its descendants when the request ends. Agent permission requests are cancelled by default. ACP streaming is available for unconstrained text requests; JSON Schema-constrained streaming and application-defined tool calls are not implemented by this initial adapter.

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
- Client-defined tool calls are not supported. A tool call returned by the endpoint raises `UnsupportedFeatureError`.
- The base URL must be an absolute HTTP or HTTPS URL and is extended with `/chat/completions`.
- SIWC is not yet available in this checkout.
