"""Stderr forwarding behavior for ACP subprocess transports."""

import asyncio
import inspect
from contextlib import asynccontextmanager

import pytest

from unified_ai_client import ConfigurationError
from unified_ai_client.providers import AcpClient, AcpStderrMode


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (AcpStderrMode.INHERIT, None),
        (AcpStderrMode.PIPE, asyncio.subprocess.PIPE),
        (AcpStderrMode.DEVNULL, asyncio.subprocess.DEVNULL),
    ],
)
@pytest.mark.asyncio
async def test_agent_transport_applies_stderr_mode(mode, expected, monkeypatch, tmp_path):
    stdout = asyncio.StreamReader()
    stdout.feed_data(b"UNIFIED_AI_CLIENT_WINDOWS_JOB_READY\n")
    stdout.feed_eof()
    stderr = asyncio.StreamReader()
    stderr.feed_data(b"discarded diagnostic\n")
    stderr.feed_eof()
    captured = {}

    class FakeWriter:
        async def drain(self):
            return None

        def close(self):
            return None

        async def wait_closed(self):
            return None

    process = type("FakeProcess", (), {"stderr": stderr})()

    @asynccontextmanager
    async def fake_spawn(*args, **kwargs):
        captured.update(kwargs)
        yield stdout, FakeWriter(), process

    monkeypatch.setattr(
        "unified_ai_client.providers.acp.acp.spawn_stdio_transport",
        fake_spawn,
    )
    client = AcpClient(["fake-agent"], cwd=tmp_path, stderr_mode=mode)

    async with client._agent_transport():
        pass

    assert captured["stderr"] == expected
    if mode is AcpStderrMode.PIPE:
        assert await stderr.read() == b""


@pytest.mark.asyncio
async def test_agent_transport_defaults_to_discarding_stderr(monkeypatch, tmp_path):
    stdout = asyncio.StreamReader()
    stdout.feed_data(b"UNIFIED_AI_CLIENT_WINDOWS_JOB_READY\n")
    stdout.feed_eof()
    captured = {}

    @asynccontextmanager
    async def fake_spawn(*args, **kwargs):
        captured.update(kwargs)
        yield stdout, object(), type("FakeProcess", (), {"stderr": None})()

    monkeypatch.setattr(
        "unified_ai_client.providers.acp.acp.spawn_stdio_transport",
        fake_spawn,
    )
    client = AcpClient(["fake-agent"], cwd=tmp_path)

    async with client._agent_transport():
        pass

    assert captured["stderr"] == asyncio.subprocess.DEVNULL


@pytest.mark.asyncio
async def test_agent_transport_rejects_invalid_stderr_mode(tmp_path):
    with pytest.raises(ConfigurationError, match="stderr_mode"):
        AcpClient(["fake-agent"], cwd=tmp_path, stderr_mode="inherit-ish")


def test_stderr_mode_is_appended_to_keyword_only_constructor_parameters() -> None:
    parameters = list(inspect.signature(AcpClient.__init__).parameters)

    assert parameters[-1] == "stderr_mode"
    assert parameters[-2:] == ["json_schema_max_retries", "stderr_mode"]
    assert parameters[parameters.index("permission_policy") + 1] == "permission_observer"
