"""Offline tests for the provider validation CLI and TOML profiles."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any

import pytest

from unified_ai_client.errors import ConfigurationError
from unified_ai_client.models import (
    GenerationCompleted,
    GenerationRequest,
    GenerationResponse,
    TextCompletionRequest,
    TextDelta,
)
from unified_ai_client import cli
from unified_ai_client.config import create_client, load_profile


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

    assert set(profiles) == {"local", "codex", "claude", "bob", "chatgpt"}


def test_public_profile_api_loads_one_profile_and_creates_default_acp_workspace(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path / "settings.toml",
        '[profiles.agent]\nprovider="acp"\ncommand=["fake-agent"]\nmodel="model-id"\n',
    )

    profile = load_profile(config, "agent")
    client = asyncio.run(create_client(profile))

    assert profile.cwd == tmp_path / ".unified-ai-client-workspace"
    assert profile.config_directory == tmp_path
    assert (tmp_path / ".unified-ai-client-workspace").is_dir()
    assert client._cwd == tmp_path / ".unified-ai-client-workspace"
    asyncio.run(client.aclose())


def test_siwc_profile_accepts_effort_and_openai_profile_rejects_it(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path / "settings.toml",
        '[profiles.chatgpt]\nprovider="siwc"\napp_id="app"\napp_name="App"\nmodel="m"\neffort="high"\n',
    )

    assert load_profile(config, "chatgpt").effort == "high"

    invalid = _write_config(
        tmp_path / "invalid.toml",
        '[profiles.remote]\nprovider="openai-compatible"\nbase_url="http://localhost/v1"\nmodel="m"\neffort="high"\n',
    )
    with pytest.raises(ConfigurationError, match="unsupported fields"):
        load_profile(invalid, "remote")


def test_acp_profile_parses_selection_and_redacts_environment_values(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path / "settings.toml",
        '[profiles.agent]\nprovider="acp"\ncommand=["agent"]\nmodel="bob-auto"\n'
        'mode="ask"\neffort="high"\nrouter_model="bob-auto"\n'
        '[profiles.agent.env]\nAGENT_TOKEN="private-value"\n',
    )

    profile = load_profile(config, "agent")

    assert (profile.mode, profile.effort, profile.router_model) == ("ask", "high", "bob-auto")
    assert profile.env == {"AGENT_TOKEN": "private-value"}
    assert "private-value" not in repr(profile)


def test_list_options_prints_adapter_model_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    class DiscoveryClient:
        async def __aenter__(self) -> DiscoveryClient:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def list_models(self) -> tuple[object, ...]:
            from unified_ai_client.providers.acp import AcpOption

            return (AcpOption("model-id", "Model Name"),)

    async def fake_create_client(_: cli.BackendProfile) -> DiscoveryClient:
        return DiscoveryClient()

    monkeypatch.setattr(cli, "create_client", fake_create_client)
    output = io.StringIO()
    profile = cli.BackendProfile(name="agent", provider="acp", model="model-id")

    asyncio.run(cli.list_options(profile, "models", output=output))

    assert output.getvalue() == "model-id\tModel Name\n"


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


def test_acp_profile_passes_mode_effort_router_and_environment_to_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.test]\nprovider="acp"\ncommand=["agent"]\nmodel="router"\n'
        'mode="ask"\neffort="high"\nrouter_model="router"\npermission_policy="allow_once"\n'
        '[profiles.test.env]\nLANG="en"\n',
    )
    captured: dict[str, Any] = {}

    class FakeACP:
        def __init__(self, command: list[str], **kwargs: object) -> None:
            captured.update(command=command, **kwargs)

    monkeypatch.setattr(cli, "AcpClient", FakeACP)
    asyncio.run(cli.create_client(load_profile(config, "test")))

    assert captured["mode"] == "ask"
    assert captured["effort"] == "high"
    assert captured["router_model"] == "router"
    assert captured["permission_policy"].value == "allow_once"
    assert captured["env"] == {"LANG": "en"}


@pytest.mark.parametrize("policy", ['"always"', 'true', '[]'])
def test_acp_profile_rejects_unknown_permission_policy(tmp_path: Path, policy: str) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.test]\nprovider="acp"\ncommand=["agent"]\nmodel="m"\n'
        f"permission_policy={policy}\n",
    )

    with pytest.raises(ConfigurationError, match="permission_policy"):
        load_profile(config, "test")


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


class FakeTextClient:
    def __init__(self) -> None:
        self.request: TextCompletionRequest | None = None

    async def __aenter__(self) -> FakeTextClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def complete_text(self, request: TextCompletionRequest) -> GenerationResponse:
        self.request = request
        return GenerationResponse("completion", "stop")

    async def stream_text(self, request: TextCompletionRequest):
        self.request = request
        yield TextDelta("streamed")
        yield GenerationCompleted("stop")


class FakeWorker:
    def __init__(self) -> None:
        self.requests: list[GenerationRequest] = []

    async def __aenter__(self) -> FakeWorker:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def generate(self, request: GenerationRequest) -> GenerationResponse:
        self.requests.append(request)
        return GenerationResponse(f"answer {len(self.requests)}", "end_turn")


class FakeAcpClient:
    def __init__(self) -> None:
        self.worker = FakeWorker()

    async def __aenter__(self) -> FakeAcpClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def open_worker(self) -> FakeWorker:
        return self.worker


def test_complete_text_prints_completion_and_uses_raw_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = cli.BackendProfile(
        name="test", provider="openai-compatible", model="m", base_url="http://localhost/v1"
    )
    client = FakeTextClient()
    output = io.StringIO()
    monkeypatch.setattr(cli, "OpenAICompatibleClient", FakeTextClient)
    monkeypatch.setattr(cli, "create_client", lambda _: _return_client(client))

    asyncio.run(cli.complete_text(profile, "raw prompt", output=output))

    assert output.getvalue() == "completion\n"
    assert client.request == TextCompletionRequest("m", "raw prompt")


def test_complete_text_streams_events(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = cli.BackendProfile(
        name="test", provider="openai-compatible", model="m", base_url="http://localhost/v1"
    )
    client = FakeTextClient()
    output = io.StringIO()
    monkeypatch.setattr(cli, "OpenAICompatibleClient", FakeTextClient)
    monkeypatch.setattr(cli, "create_client", lambda _: _return_client(client))

    asyncio.run(cli.complete_text(profile, "raw prompt", stream=True, output=output))

    assert output.getvalue() == "streamed\n"


def test_worker_command_reuses_one_worker_for_all_prompts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = cli.BackendProfile(
        name="test", provider="acp", model="m", command=("agent",), cwd=Path(".")
    )
    client = FakeAcpClient()
    output = io.StringIO()
    monkeypatch.setattr(cli, "AcpClient", FakeAcpClient)
    monkeypatch.setattr(cli, "create_client", lambda _: _return_client(client))

    asyncio.run(cli.ask_with_worker(profile, ("first", "second"), output=output))

    assert output.getvalue() == "answer 1\nanswer 2\n"
    assert [request.messages[0].content for request in client.worker.requests] == ["first", "second"]


def test_worker_parser_accepts_multiple_prompts() -> None:
    args = cli._parser().parse_args(
        ["worker", "--profile", "codex", "--prompt", "first", "--prompt", "second"]
    )

    assert args.command == "worker"
    assert args.prompt == ["first", "second"]


def test_complete_text_rejects_non_openai_profile_before_client_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = cli.BackendProfile(
        name="test", provider="acp", model="m", command=("agent",), cwd=Path(".")
    )

    async def fail_create_client(_: cli.BackendProfile) -> FakeClient:
        raise AssertionError("client creation should not be attempted")

    monkeypatch.setattr(cli, "create_client", fail_create_client)
    with pytest.raises(ConfigurationError, match="OpenAI-compatible"):
        asyncio.run(cli.complete_text(profile, "raw prompt"))


def test_main_accepts_complete_command_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.local]\nprovider="openai-compatible"\nbase_url="http://localhost/v1"\nmodel="m"\n',
    )
    client = FakeTextClient()
    monkeypatch.setattr(cli, "OpenAICompatibleClient", FakeTextClient)
    monkeypatch.setattr(cli, "create_client", lambda _: _return_client(client))

    status = cli.main(
        [
            "complete",
            "--config",
            str(config),
            "--profile",
            "local",
            "--prompt",
            "raw prompt",
            "--temperature",
            "0.2",
            "--max-tokens",
            "64",
            "--stop",
            "END",
            "--stop",
            "STOP",
        ]
    )

    captured = capsys.readouterr()
    assert status == 0
    assert captured.out == "completion\n"
    assert captured.err == ""
    assert client.request == TextCompletionRequest(
        "m", "raw prompt", temperature=0.2, max_tokens=64, stop=("END", "STOP")
    )


def test_main_reports_keyboard_interrupt_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(
        tmp_path / "config.toml",
        '[profiles.local]\nprovider="openai-compatible"\nbase_url="http://localhost/v1"\nmodel="m"\n',
    )

    def interrupt(awaitable: object) -> None:
        getattr(awaitable, "close")()
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.asyncio, "run", interrupt)

    status = cli.main(
        ["complete", "--config", str(config), "--profile", "local", "--prompt", "raw prompt"]
    )

    captured = capsys.readouterr()
    assert status == 130
    assert captured.out == ""
    assert captured.err == "error: interrupted\n"
