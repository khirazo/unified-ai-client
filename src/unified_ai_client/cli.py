"""Small command-line entry point for validating configured providers."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import TextIO

from unified_ai_client.config import (
    BackendProfile,
    ProviderClient,
    _create_client,
    load_profiles,
)
from unified_ai_client.errors import ClientError, ConfigurationError
from unified_ai_client.models import (
    GenerationCompleted,
    GenerationRequest,
    GenerationResponse,
    Message,
    TextCompletionRequest,
    TextDelta,
)
from unified_ai_client.providers.acp import AcpOption
from unified_ai_client.providers.openai_compatible import OpenAICompatibleModel
from unified_ai_client.providers.siwc import SIWCModel
from unified_ai_client.providers.acp import AcpClient
from unified_ai_client.providers.openai_compatible import OpenAICompatibleClient
from unified_ai_client.providers.siwc import SIWCResponsesClient
from unified_ai_client.providers.siwc_auth import SIWCAuthenticator


async def create_client(profile: BackendProfile) -> ProviderClient:
    """Create a profile client through the public library factory."""
    return await _create_client(
        profile,
        factories={
            "openai": OpenAICompatibleClient,
            "acp": AcpClient,
            "authenticator": SIWCAuthenticator,
            "siwc": SIWCResponsesClient,
        },
    )


async def ask(
    profile: BackendProfile,
    prompt: str,
    *,
    stream: bool = False,
    output: TextIO | None = None,
) -> None:
    """Send one text prompt through the selected adapter and print its answer."""
    if not prompt.strip():
        raise ConfigurationError("Prompt must not be empty.")
    destination = output or sys.stdout
    client: ProviderClient = await create_client(profile)
    request = GenerationRequest(
        profile.model,
        (Message("user", prompt),),
        effort=profile.effort,
    )
    async with client as adapter:
        if stream:
            async for event in adapter.stream(request):
                if isinstance(event, TextDelta):
                    destination.write(event.text)
                    destination.flush()
                elif isinstance(event, GenerationCompleted):
                    destination.write("\n")
                    destination.flush()
        else:
            response = await adapter.generate(request)
            if not isinstance(response, GenerationResponse):
                raise ClientError("Provider returned an invalid generation result.")
            destination.write(response.text + "\n")
            destination.flush()


async def list_options(
    profile: BackendProfile,
    kind: str,
    *,
    output: TextIO | None = None,
) -> None:
    """Print model, effort, or mode choices from the selected adapter."""
    if kind not in {"models", "efforts", "modes"}:
        raise ConfigurationError("Unknown discovery category.")
    destination = output or sys.stdout
    client = await create_client(profile)
    async with client as adapter:
        values = await getattr(adapter, f"list_{kind}")()
    for item in values:
        if isinstance(item, OpenAICompatibleModel):
            value, label = item.model_id, item.owned_by
        elif isinstance(item, SIWCModel):
            value, label = item.slug, item.display_name
        elif isinstance(item, AcpOption):
            value, label = item.value, item.display_name
        else:
            value, label = item, None
        destination.write(f"{value}\t{label}" if label and label != value else str(value))
        destination.write("\n")


async def complete_text(
    profile: BackendProfile,
    prompt: str,
    *,
    stream: bool = False,
    temperature: float | None = None,
    max_tokens: int | None = None,
    stop: tuple[str, ...] = (),
    output: TextIO | None = None,
) -> None:
    """Send a raw prompt through an OpenAI-compatible Text Completions endpoint."""
    if not prompt.strip():
        raise ConfigurationError("Prompt must not be empty.")
    if profile.provider != "openai-compatible":
        raise ConfigurationError("The complete command requires an OpenAI-compatible profile.")
    client = await create_client(profile)
    if not isinstance(client, OpenAICompatibleClient):
        raise ConfigurationError("The complete command requires an OpenAI-compatible profile.")
    destination = output or sys.stdout
    request = TextCompletionRequest(
        profile.model,
        prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        stop=stop or None,
    )
    async with client:
        if stream:
            async for event in client.stream_text(request):
                if isinstance(event, TextDelta):
                    destination.write(event.text)
                    destination.flush()
                elif isinstance(event, GenerationCompleted):
                    destination.write("\n")
                    destination.flush()
        else:
            response = await client.complete_text(request)
            destination.write(response.text + "\n")
            destination.flush()


async def ask_with_worker(
    profile: BackendProfile,
    prompts: tuple[str, ...],
    *,
    output: TextIO | None = None,
) -> None:
    """Run multiple independent prompts over one reusable ACP worker connection."""
    if not prompts or any(not prompt.strip() for prompt in prompts):
        raise ConfigurationError("At least one non-empty prompt is required.")
    if profile.provider != "acp":
        raise ConfigurationError("The worker command requires an ACP profile.")
    client = await create_client(profile)
    if not isinstance(client, AcpClient):
        raise ConfigurationError("The worker command requires an ACP profile.")
    destination = output or sys.stdout
    async with client:
        async with client.open_worker() as worker:
            for prompt in prompts:
                response = await worker.generate(
                    GenerationRequest(
                        profile.model,
                        (Message("user", prompt),),
                        effort=profile.effort,
                    )
                )
                destination.write(response.text + "\n")
                destination.flush()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="unified-ai-client")
    subparsers = parser.add_subparsers(dest="command", required=True)
    ask_parser = subparsers.add_parser("ask", help="send a text prompt to a configured provider")
    ask_parser.add_argument("--config", type=Path, default=Path("unified-ai-client.toml"))
    ask_parser.add_argument("--profile", required=True)
    ask_parser.add_argument("--prompt", required=True)
    ask_parser.add_argument("--stream", action="store_true")
    complete_parser = subparsers.add_parser(
        "complete", help="send a raw prompt through OpenAI-compatible Text Completions"
    )
    complete_parser.add_argument("--config", type=Path, default=Path("unified-ai-client.toml"))
    complete_parser.add_argument("--profile", required=True)
    complete_parser.add_argument("--prompt", required=True)
    complete_parser.add_argument("--stream", action="store_true")
    complete_parser.add_argument("--temperature", type=float)
    complete_parser.add_argument("--max-tokens", type=int)
    complete_parser.add_argument(
        "--stop", action="append", default=[], help="stop sequence; may be repeated"
    )
    worker_parser = subparsers.add_parser(
        "worker", help="send multiple independent prompts over one ACP worker"
    )
    worker_parser.add_argument("--config", type=Path, default=Path("unified-ai-client.toml"))
    worker_parser.add_argument("--profile", required=True)
    worker_parser.add_argument(
        "--prompt", action="append", required=True, help="prompt to run; may be repeated"
    )
    list_parser = subparsers.add_parser("list", help="inspect provider choices")
    list_subparsers = list_parser.add_subparsers(dest="list_kind", required=True)
    for kind in ("models", "efforts", "modes"):
        kind_parser = list_subparsers.add_parser(kind)
        kind_parser.add_argument("--config", type=Path, default=Path("unified-ai-client.toml"))
        kind_parser.add_argument("--profile", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return a process exit status."""
    args = _parser().parse_args(argv)
    try:
        profiles = load_profiles(args.config)
        profile = profiles.get(args.profile)
        if profile is None:
            raise ConfigurationError(f"Profile {args.profile!r} is not defined in the config file.")
        if args.command == "ask":
            asyncio.run(ask(profile, args.prompt, stream=args.stream))
        elif args.command == "complete":
            asyncio.run(
                complete_text(
                    profile,
                    args.prompt,
                    stream=args.stream,
                    temperature=args.temperature,
                    max_tokens=args.max_tokens,
                    stop=tuple(args.stop),
                )
            )
        elif args.command == "worker":
            asyncio.run(ask_with_worker(profile, tuple(args.prompt)))
        else:
            asyncio.run(list_options(profile, args.list_kind))
    except ClientError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
