"""Small command-line entry point for validating configured providers."""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import re
import sys
import tomllib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TextIO

from unified_ai_client.errors import ClientError, ConfigurationError
from unified_ai_client.models import GenerationCompleted, GenerationRequest, GenerationResponse, Message, TextDelta
from unified_ai_client.providers.acp import AcpClient
from unified_ai_client.providers.openai_compatible import OpenAICompatibleClient
from unified_ai_client.providers.siwc import SIWCResponsesClient
from unified_ai_client.providers.siwc_auth import SIWCAuthenticator

_PROVIDER_FIELDS = {
    "openai-compatible": {"base_url", "api_key_env"},
    "acp": {"command", "cwd"},
    "siwc": {"app_id", "app_name"},
}
_COMMON_FIELDS = {"provider", "model", "timeout_seconds", "json_schema_max_retries"}
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


@dataclass(frozen=True, slots=True)
class BackendProfile:
    """Validated non-secret settings for one backend profile."""

    name: str
    provider: str
    model: str
    base_url: str | None = None
    api_key_env: str | None = None
    command: tuple[str, ...] | None = None
    cwd: Path | None = None
    app_id: str | None = None
    app_name: str | None = None
    timeout_seconds: float = 120.0
    json_schema_max_retries: int = 2


class _ProviderClient(Protocol):
    async def __aenter__(self) -> _ProviderClient: ...

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None: ...

    async def generate(self, request: GenerationRequest) -> GenerationResponse: ...

    def stream(
        self,
        request: GenerationRequest,
    ) -> AsyncIterator[TextDelta | GenerationCompleted]: ...


def load_profiles(path: str | Path) -> dict[str, BackendProfile]:
    """Load and validate profiles from a TOML file without reading secret values."""
    config_path = Path(path).expanduser().resolve()
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigurationError(f"Could not read CLI config file: {config_path}") from error
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigurationError("CLI config file must contain valid UTF-8 TOML.") from error
    if not isinstance(raw, dict) or set(raw) != {"profiles"}:
        raise ConfigurationError("CLI config must contain only a [profiles] table.")
    raw_profiles = raw.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ConfigurationError("CLI config must define at least one profile.")

    profiles: dict[str, BackendProfile] = {}
    for name, values in raw_profiles.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(values, dict):
            raise ConfigurationError("Every CLI profile must have a name and a TOML table.")
        profiles[name] = _parse_profile(name, values, config_path.parent)
    return profiles


def _parse_profile(name: str, values: dict[str, object], config_directory: Path) -> BackendProfile:
    provider = values.get("provider")
    model = values.get("model")
    if not isinstance(provider, str) or provider not in _PROVIDER_FIELDS:
        raise ConfigurationError(f"Profile {name!r} has an unsupported provider.")
    if not isinstance(model, str) or not model.strip():
        raise ConfigurationError(f"Profile {name!r} requires a non-empty model.")
    allowed = _COMMON_FIELDS | _PROVIDER_FIELDS[provider]
    unknown = set(values) - allowed
    if unknown:
        raise ConfigurationError(f"Profile {name!r} contains unsupported fields.")
    timeout_seconds = values.get("timeout_seconds", 120.0)
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ConfigurationError(f"Profile {name!r} timeout_seconds must be finite and positive.")
    retries = values.get("json_schema_max_retries", 2)
    if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 10:
        raise ConfigurationError(f"Profile {name!r} json_schema_max_retries must be between 0 and 10.")

    if provider == "openai-compatible":
        base_url = values.get("base_url")
        api_key_env = values.get("api_key_env")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigurationError(f"Profile {name!r} requires base_url.")
        if api_key_env is not None and (
            not isinstance(api_key_env, str) or not _ENV_NAME.fullmatch(api_key_env)
        ):
            raise ConfigurationError(f"Profile {name!r} api_key_env must name an environment variable.")
        return BackendProfile(
            name, provider, model, base_url=base_url, api_key_env=api_key_env,
            timeout_seconds=float(timeout_seconds), json_schema_max_retries=retries,
        )

    if provider == "acp":
        command = values.get("command")
        cwd_value = values.get("cwd")
        if not isinstance(command, list) or not command or not all(
            isinstance(part, str) and part.strip() for part in command
        ):
            raise ConfigurationError(f"Profile {name!r} requires command as a non-empty string array.")
        if not isinstance(cwd_value, str) or not cwd_value.strip():
            raise ConfigurationError(f"Profile {name!r} requires cwd.")
        cwd = Path(cwd_value).expanduser()
        if not cwd.is_absolute():
            cwd = config_directory / cwd
        return BackendProfile(
            name, provider, model, command=tuple(command), cwd=cwd.resolve(),
            timeout_seconds=float(timeout_seconds), json_schema_max_retries=retries,
        )

    app_id = values.get("app_id")
    app_name = values.get("app_name")
    if not isinstance(app_id, str) or not app_id.strip():
        raise ConfigurationError(f"Profile {name!r} requires app_id.")
    if not isinstance(app_name, str) or not app_name.strip():
        raise ConfigurationError(f"Profile {name!r} requires app_name.")
    return BackendProfile(
        name, provider, model, app_id=app_id, app_name=app_name,
        timeout_seconds=float(timeout_seconds), json_schema_max_retries=retries,
    )


async def create_client(profile: BackendProfile) -> _ProviderClient:
    """Create the selected adapter, authenticating SIWC only when needed."""
    if profile.provider == "openai-compatible":
        api_key = os.environ.get(profile.api_key_env) if profile.api_key_env else None
        if profile.api_key_env and not api_key:
            raise ConfigurationError(
                f"Required API key environment variable {profile.api_key_env!r} is not set."
            )
        return OpenAICompatibleClient(
            profile.base_url or "",
            api_key=api_key,
            timeout_seconds=profile.timeout_seconds,
            json_schema_max_retries=profile.json_schema_max_retries,
        )
    if profile.provider == "acp":
        return AcpClient(
            list(profile.command or ()),
            cwd=profile.cwd or Path.cwd(),
            timeout_seconds=profile.timeout_seconds,
            json_schema_max_retries=profile.json_schema_max_retries,
        )
    if profile.provider == "siwc":
        authenticator = SIWCAuthenticator(profile.app_id or "", profile.app_name or "")
        if await authenticator.status() is None:
            await authenticator.login()
        return SIWCResponsesClient(
            authenticator,
            timeout_seconds=profile.timeout_seconds,
            json_schema_max_retries=profile.json_schema_max_retries,
        )
    raise ConfigurationError("The selected provider is not supported by this CLI.")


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
    client = await create_client(profile)
    request = GenerationRequest(profile.model, (Message("user", prompt),))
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="unified-ai-client")
    subparsers = parser.add_subparsers(dest="command", required=True)
    ask_parser = subparsers.add_parser("ask", help="send a text prompt to a configured provider")
    ask_parser.add_argument("--config", type=Path, default=Path("unified-ai-client.toml"))
    ask_parser.add_argument("--profile", required=True)
    ask_parser.add_argument("--prompt", required=True)
    ask_parser.add_argument("--stream", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return a process exit status."""
    args = _parser().parse_args(argv)
    try:
        profiles = load_profiles(args.config)
        profile = profiles.get(args.profile)
        if profile is None:
            raise ConfigurationError(f"Profile {args.profile!r} is not defined in the config file.")
        asyncio.run(ask(profile, args.prompt, stream=args.stream))
    except ClientError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
