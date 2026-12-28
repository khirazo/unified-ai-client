"""Load non-secret backend profiles and create provider clients."""

from __future__ import annotations

import math
import os
import re
import tomllib
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from unified_ai_client.errors import ConfigurationError
from unified_ai_client.models import (
    GenerationCompleted,
    GenerationRequest,
    GenerationResponse,
    TextDelta,
)

if TYPE_CHECKING:
    from unified_ai_client.providers.acp import AcpOption
    from unified_ai_client.providers.openai_compatible import OpenAICompatibleModel
    from unified_ai_client.providers.siwc import SIWCModel
_PROVIDER_FIELDS = {
    "openai-compatible": {"base_url", "api_key_env"},
    "acp": {"command", "cwd", "mode", "effort", "router_model", "permission_policy", "env"},
    "siwc": {"app_id", "app_name", "effort"},
}
_COMMON_FIELDS = {"provider", "model", "timeout_seconds", "json_schema_max_retries"}
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


@dataclass(frozen=True, slots=True, repr=False)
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
    effort: str | None = None
    mode: str | None = None
    router_model: str | None = None
    env: Mapping[str, str] | None = None
    timeout_seconds: float = 120.0
    json_schema_max_retries: int = 2
    config_directory: Path | None = None
    permission_policy: str = "deny"

    def __repr__(self) -> str:
        env_keys = tuple(self.env) if self.env else ()
        return (
            f"BackendProfile(name={self.name!r}, provider={self.provider!r}, model={self.model!r}, "
            f"cwd={self.cwd!r}, env_keys={env_keys!r})"
        )


class ProviderClient(Protocol):
    """Common lifecycle, generation, and discovery surface returned by the profile factory."""

    async def __aenter__(self) -> ProviderClient: ...

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None: ...

    async def generate(self, request: GenerationRequest) -> GenerationResponse: ...

    async def list_models(self) -> tuple[OpenAICompatibleModel | SIWCModel | AcpOption, ...]: ...

    async def list_efforts(self) -> tuple[str | AcpOption, ...]: ...

    async def list_modes(self) -> tuple[str | AcpOption, ...]: ...

    def stream(
        self,
        request: GenerationRequest,
    ) -> AsyncIterator[TextDelta | GenerationCompleted]: ...


def load_profiles(path: str | Path) -> dict[str, BackendProfile]:
    """Load and validate every profile in a TOML file without reading secret values."""
    config_path = Path(path).expanduser().resolve()
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigurationError(f"Could not read config file: {config_path}") from error
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigurationError("Config file must contain valid UTF-8 TOML.") from error
    if not isinstance(raw, dict) or set(raw) != {"profiles"}:
        raise ConfigurationError("Config must contain only a [profiles] table.")
    raw_profiles = raw.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ConfigurationError("Config must define at least one profile.")

    profiles: dict[str, BackendProfile] = {}
    for name, values in raw_profiles.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(values, dict):
            raise ConfigurationError("Every profile must have a name and a TOML table.")
        profiles[name] = _parse_profile(name, values, config_path.parent)
    return profiles


def load_profile(path: str | Path, name: str) -> BackendProfile:
    """Load one named profile from a TOML file."""
    profiles = load_profiles(path)
    try:
        return profiles[name]
    except KeyError as error:
        raise ConfigurationError(f"Profile {name!r} is not defined in the config file.") from error


def _parse_profile(name: str, values: dict[str, object], config_directory: Path) -> BackendProfile:
    provider = values.get("provider")
    model = values.get("model")
    if not isinstance(provider, str) or provider not in _PROVIDER_FIELDS:
        raise ConfigurationError(f"Profile {name!r} has an unsupported provider.")
    if not isinstance(model, str) or not model.strip():
        raise ConfigurationError(f"Profile {name!r} requires a non-empty model.")
    allowed = _COMMON_FIELDS | _PROVIDER_FIELDS[provider]
    if set(values) - allowed:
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

    common = {
        "name": name,
        "provider": provider,
        "model": model,
        "timeout_seconds": float(timeout_seconds),
        "json_schema_max_retries": retries,
        "config_directory": config_directory,
    }
    if provider == "openai-compatible":
        base_url = values.get("base_url")
        api_key_env = values.get("api_key_env")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ConfigurationError(f"Profile {name!r} requires base_url.")
        if api_key_env is not None and (
            not isinstance(api_key_env, str) or not _ENV_NAME.fullmatch(api_key_env)
        ):
            raise ConfigurationError(f"Profile {name!r} api_key_env must name an environment variable.")
        return BackendProfile(**common, base_url=base_url, api_key_env=api_key_env)

    if provider == "acp":
        command = values.get("command")
        cwd_value = values.get("cwd", ".unified-ai-client-workspace")
        if not isinstance(command, list) or not command or not all(
            isinstance(part, str) and part.strip() for part in command
        ):
            raise ConfigurationError(f"Profile {name!r} requires command as a non-empty string array.")
        if not isinstance(cwd_value, str) or not cwd_value.strip():
            raise ConfigurationError(f"Profile {name!r} cwd must be a non-empty path.")
        mode = values.get("mode")
        effort = values.get("effort")
        router_model = values.get("router_model")
        permission_policy = values.get("permission_policy", "deny")
        if not isinstance(permission_policy, str) or permission_policy not in {"deny", "allow_once"}:
            raise ConfigurationError(
                f"Profile {name!r} permission_policy must be 'deny' or 'allow_once'."
            )
        for field_name, field_value in (
            ("mode", mode), ("effort", effort), ("router_model", router_model)
        ):
            if field_value is not None and (
                not isinstance(field_value, str) or not field_value.strip()
            ):
                raise ConfigurationError(f"Profile {name!r} {field_name} must be non-empty text.")
        env = values.get("env", {})
        if not isinstance(env, dict) or not all(
            isinstance(key, str) and _ENV_NAME.fullmatch(key) and isinstance(value, str)
            for key, value in env.items()
        ):
            raise ConfigurationError(f"Profile {name!r} env must map environment names to text values.")
        cwd = Path(cwd_value).expanduser()
        if not cwd.is_absolute():
            cwd = config_directory / cwd
        return BackendProfile(
            **common,
            command=tuple(command),
            cwd=cwd.resolve(),
            mode=mode,
            effort=effort,
            router_model=router_model,
            permission_policy=permission_policy,
            env=dict(env),
        )

    app_id = values.get("app_id")
    app_name = values.get("app_name")
    if not isinstance(app_id, str) or not app_id.strip():
        raise ConfigurationError(f"Profile {name!r} requires app_id.")
    if not isinstance(app_name, str) or not app_name.strip():
        raise ConfigurationError(f"Profile {name!r} requires app_name.")
    effort = values.get("effort")
    if effort is not None and (not isinstance(effort, str) or not effort.strip()):
        raise ConfigurationError(f"Profile {name!r} effort must be a non-empty string.")
    return BackendProfile(**common, app_id=app_id, app_name=app_name, effort=effort)


async def create_client(profile: BackendProfile) -> ProviderClient:
    """Create the selected adapter, authenticating SIWC only when needed."""
    return await _create_client(profile, {})


async def _create_client(
    profile: BackendProfile,
    factories: dict[str, Callable[..., object]],
) -> ProviderClient:
    from unified_ai_client.providers.acp import AcpClient, AcpPermissionPolicy
    from unified_ai_client.providers.openai_compatible import OpenAICompatibleClient
    from unified_ai_client.providers.siwc import SIWCResponsesClient
    from unified_ai_client.providers.siwc_auth import SIWCAuthenticator

    if profile.provider == "openai-compatible":
        api_key = os.environ.get(profile.api_key_env) if profile.api_key_env else None
        if profile.api_key_env and not api_key:
            raise ConfigurationError(
                f"Required API key environment variable {profile.api_key_env!r} is not set."
            )
        factory = factories.get("openai", OpenAICompatibleClient)
        return factory(
            profile.base_url or "",
            api_key=api_key,
            timeout_seconds=profile.timeout_seconds,
            json_schema_max_retries=profile.json_schema_max_retries,
        )
    if profile.provider == "acp":
        try:
            permission_policy = AcpPermissionPolicy(profile.permission_policy)
        except ValueError as error:
            raise ConfigurationError(
                "ACP permission_policy must be 'deny' or 'allow_once'."
            ) from error
        cwd = profile.cwd or (
            (profile.config_directory or Path.cwd()) / ".unified-ai-client-workspace"
        )
        cwd.mkdir(parents=True, exist_ok=True)
        factory = factories.get("acp", AcpClient)
        return factory(
            list(profile.command or ()),
            cwd=cwd,
            env=profile.env,
            mode=profile.mode,
            effort=profile.effort,
            router_model=profile.router_model,
            permission_policy=permission_policy,
            timeout_seconds=profile.timeout_seconds,
            json_schema_max_retries=profile.json_schema_max_retries,
        )
    if profile.provider == "siwc":
        authenticator_factory = factories.get("authenticator", SIWCAuthenticator)
        client_factory = factories.get("siwc", SIWCResponsesClient)
        authenticator = authenticator_factory(profile.app_id or "", profile.app_name or "")
        if await authenticator.status() is None:
            await authenticator.login()
        return client_factory(
            authenticator,
            timeout_seconds=profile.timeout_seconds,
            json_schema_max_retries=profile.json_schema_max_retries,
        )
    raise ConfigurationError("The selected provider is not supported.")
