"""Offline tests for the provider validation CLI and TOML profiles."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest

from unified_ai_client.errors import ConfigurationError
from unified_ai_client.models import GenerationCompleted, GenerationRequest, GenerationResponse, TextDelta
from unified_ai_client import cli


def _write_config(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_load_profiles_supports_openai_acp_and_siwc(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path / "unified-ai-client.toml",
        '''
[profiles.remote]
provider = "openai-compatible"
base_url = "http://localhost:1234/v1"
model = "local-model"
api_key_env = "LOCAL_LLM_KEY"

[profiles.agent]
provider = "acp"
command = ["codex-acp"]
cwd = "workspace"
model = "gpt-5-codex"

[profiles.chatgpt]
provider = "siwc"
app_id = "com.example.validation"
app_name = "Validation Tool"
model = "gpt-model"
''',
    )

    profiles = cli.load_profiles(config)

    assert profiles["remote"].provider == "openai-compatible"
    assert profiles["remote"].api_key_env == "LOCAL_LLM_KEY"
    assert profiles["agent"].command == ("codex-acp",)
    assert profiles["agent"].cwd == tmp_path / "workspace"
    assert profiles["chatgpt"].app_id == "com.example.validation"


def test_checked_in_example_config_loads_all_provider_profiles() -> None:
    example = Path(__file__).parents[2] / "unified-ai-client.example.toml"

    profiles = cli.load_profiles(example)

    assert set(profiles) == {"local", "codex", "chatgpt"}


@pytest.mark.parametrize(
    "profile_body",
    [
        'provider = "unknown"\nmodel = "x"',
        'provider = "openai-compatible"\nmodel = "x"\nbase_url = "http://localhost/v1"\napi_key = "secret"',
        'provider = "acp"\nmodel = "x"\ncommand = "codex-acp"\ncwd = "."',
        'provider = "siwc"\nmodel = "x"\napp_id = "app"',
    ],
)
def test_load_profiles_rejects_unknown_or_invalid_fields(tmp_path: Path, profile_body: str) -> None:
    config = _write_config(tmp_path / "bad.toml", f"[profiles.test]\n{profile_body}\n")

    with pytest.raises(ConfigurationError):
        cli.load_profiles(config)


def test_openai_profile_resolves_key_from_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.test]\nprovider="openai-compatible"\nbase_url="http://localhost/v1"\nmodel="m"\napi_key_env="TEST_KEY"\n',
    )
    profile = cli.load_profiles(config)["test"]
    monkeypatch.setenv("TEST_KEY", "fake-token")
    captured: dict[str, Any] = {}

    class FakeOpenAI:
        def __init__(self, base_url: str, **kwargs: object) -> None:
            captured.update(base_url=base_url, **kwargs)

    monkeypatch.setattr(cli, "OpenAICompatibleClient", FakeOpenAI)

    asyncio.run(cli.create_client(profile))

    assert captured["api_key"] == "fake-token"
    assert captured["base_url"] == "http://localhost/v1"


def test_openai_profile_requires_referenced_environment_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.test]\nprovider="openai-compatible"\nbase_url="http://localhost/v1"\nmodel="m"\napi_key_env="MISSING_KEY"\n',
    )
    monkeypatch.delenv("MISSING_KEY", raising=False)

    with pytest.raises(ConfigurationError, match="environment variable"):
        asyncio.run(cli.create_client(cli.load_profiles(config)["test"]))


def test_acp_profile_builds_client_with_config_relative_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.test]\nprovider="acp"\ncommand=["codex-acp"]\ncwd="agent-workspace"\nmodel="codex"\n',
    )
    captured: dict[str, Any] = {}

    class FakeACP:
        def __init__(self, command: list[str], **kwargs: object) -> None:
            captured.update(command=command, **kwargs)

    monkeypatch.setattr(cli, "AcpClient", FakeACP)

    asyncio.run(cli.create_client(cli.load_profiles(config)["test"]))

    assert captured["command"] == ["codex-acp"]
    assert captured["cwd"] == tmp_path / "agent-workspace"


def test_siwc_profile_logs_in_only_when_no_account_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.test]\nprovider="siwc"\napp_id="test.app"\napp_name="Test App"\nmodel="gpt-model"\n',
    )
    calls: list[str] = []

    class FakeAuthenticator:
        def __init__(self, app_id: str, app_name: str) -> None:
            calls.append(f"create:{app_id}:{app_name}")

        async def status(self) -> object | None:
            calls.append("status")
            return None

        async def login(self) -> object:
            calls.append("login")
            return object()

    class FakeSIWC:
        def __init__(self, authenticator: object, **kwargs: object) -> None:
            calls.append("client")

    monkeypatch.setattr(cli, "SIWCAuthenticator", FakeAuthenticator)
    monkeypatch.setattr(cli, "SIWCResponsesClient", FakeSIWC)

    asyncio.run(cli.create_client(cli.load_profiles(config)["test"]))

    assert calls == ["create:test.app:Test App", "status", "login", "client"]


class FakeClient:
    def __init__(self, events: tuple[object, ...] = ()) -> None:
        self.events = events
        self.request: GenerationRequest | None = None

    async def __aenter__(self) -> FakeClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        self.request = request
        return GenerationResponse("answer", "stop")

    async def stream(self, request: GenerationRequest):
        self.request = request
        for event in self.events:
            yield event


def test_ask_prints_single_response_and_uses_profile_model(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = cli.BackendProfile(name="test", provider="openai-compatible", model="m", base_url="http://localhost/v1")
    client = FakeClient()
    output = io.StringIO()
    monkeypatch.setattr(cli, "create_client", lambda _: _return_client(client))

    asyncio.run(cli.ask(profile, "hello", stream=False, output=output))

    assert output.getvalue() == "answer\n"
    assert client.request is not None
    assert client.request.model == "m"
    assert client.request.messages[0].content == "hello"


def test_ask_streams_text_and_prints_newline_on_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = cli.BackendProfile(name="test", provider="acp", model="m", command=("agent",), cwd=Path("."))
    client = FakeClient((TextDelta("one"), TextDelta(" two"), GenerationCompleted("end_turn")))
    output = io.StringIO()
    monkeypatch.setattr(cli, "create_client", lambda _: _return_client(client))

    asyncio.run(cli.ask(profile, "hello", stream=True, output=output))

    assert output.getvalue() == "one two\n"


def test_main_runs_ask_command_with_selected_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.local]\nprovider="openai-compatible"\nbase_url="http://localhost/v1"\nmodel="m"\n',
    )
    client = FakeClient()

    async def fake_create_client(_: cli.BackendProfile) -> FakeClient:
        return client

    monkeypatch.setattr(cli, "create_client", fake_create_client)

    status = cli.main(
        ["ask", "--config", str(config), "--profile", "local", "--prompt", "hello"]
    )

    captured = capsys.readouterr()
    assert status == 0
    assert captured.out == "answer\n"
    assert captured.err == ""


async def _return_client(client: FakeClient) -> FakeClient:
    return client
