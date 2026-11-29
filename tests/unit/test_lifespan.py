"""Application composition tests."""

from types import SimpleNamespace

import pytest

from acpbox.config import Config
from acpbox.main import lifespan


@pytest.mark.asyncio
async def test_lifespan_passes_permission_policy_to_runner(monkeypatch):
    """The configured policy reaches the worker's ACP runner."""
    captured = {}

    class FakeRunner:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def start(self):
            pass

        async def stop(self):
            pass

    monkeypatch.setattr("acpbox.main.AcpRunner", FakeRunner)
    app = SimpleNamespace(state=SimpleNamespace(config=Config(acp={"permission_policy": "allow_once"})))
    async with lifespan(app):
        assert captured["permission_policy"] == "allow_once"
