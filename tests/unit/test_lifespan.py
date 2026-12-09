"""Application composition tests."""

from types import SimpleNamespace

import pytest

from acpbox.config import Config
from acpbox.acp_stdio import AcpStdioError
from acpbox.main import _log_startup_options, _log_startup_snapshot, lifespan


@pytest.mark.asyncio
async def test_lifespan_starts_and_stops_configured_processes(monkeypatch):
    """The worker exposes a pool and manages every configured ACP process."""
    instances = []

    class FakeRunner:
        def __init__(self, **kwargs):
            self.started = False
            self.stopped = False
            instances.append(self)

        async def start(self):
            self.started = True

        async def stop(self):
            self.stopped = True

    monkeypatch.setattr("acpbox.main.AcpRunner", FakeRunner)
    app = SimpleNamespace(state=SimpleNamespace(
        config=Config(acp={"processes": 2, "log_startup_options": False})
    ))
    async with lifespan(app):
        assert len(instances) == 2
        assert all(r.started for r in instances)
        assert not any(r.stopped for r in instances)
    assert all(r.stopped for r in instances)
    assert app.state.runner is None


@pytest.mark.asyncio
async def test_lifespan_passes_permission_policy_to_runner(monkeypatch):
    """The configured policy reaches the worker's ACP runner."""
    captured = {}

    class FakeRunner:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def start(self):
            pass

        async def discover_startup_options(self):
            return {"mode": None, "model": None, "effort": None}, None, "current"

        async def stop(self):
            pass

    monkeypatch.setattr("acpbox.main.AcpRunner", FakeRunner)
    app = SimpleNamespace(state=SimpleNamespace(config=Config(acp={"permission_policy": "allow_once"})))
    async with lifespan(app):
        assert captured["permission_policy"] == "allow_once"


@pytest.mark.asyncio
async def test_startup_discovery_is_opt_out_and_logs_safe_choices(monkeypatch, caplog):
    calls = []

    class FakeRunner:
        def __init__(self, **kwargs):
            pass

        async def start(self):
            pass

        async def discover_startup_options(self):
            calls.append("discovery")
            options = {"mode": {"current": "ask", "options": [
                {"id": "ask", "description": "private-marker"},
                {"id": "bad\nprivate-marker"},
            ]}, "model": None, "effort": None}
            return options, options, "current"

        async def stop(self):
            pass

    monkeypatch.setattr("acpbox.main.AcpRunner", FakeRunner)
    caplog.set_level("INFO", logger="uvicorn.error")
    app = SimpleNamespace(state=SimpleNamespace(config=Config()))
    async with lifespan(app):
        pass
    assert calls == ["discovery"]
    assert "ask" in caplog.text
    assert "private-marker" not in caplog.text
    app.state.config.acp.log_startup_options = False
    async with lifespan(app):
        pass
    assert calls == ["discovery"]


@pytest.mark.asyncio
async def test_startup_discovery_error_is_best_effort_and_redacted(monkeypatch, caplog):
    instances = []

    class FakeRunner:
        def __init__(self, **kwargs):
            self.stopped = False
            instances.append(self)

        async def start(self):
            pass

        async def discover_startup_options(self):
            raise AcpStdioError("private-error", "acp_auth_required")

        async def stop(self):
            self.stopped = True

    monkeypatch.setattr("acpbox.main.AcpRunner", FakeRunner)
    caplog.set_level("INFO", logger="uvicorn.error")
    app = SimpleNamespace(state=SimpleNamespace(config=Config()))
    async with lifespan(app):
        runner = app.state.runner
        assert runner is not None
    assert instances[0].stopped
    assert "acp_auth_required" in caplog.text
    assert "private-error" not in caplog.text


@pytest.mark.parametrize("outcome", ["acp_auth_required", "acp_timeout", "acp_eof", "acp_agent_error"])
@pytest.mark.asyncio
async def test_setter_failure_logs_classification_and_pre_mode_snapshot(caplog, outcome):
    class FakeRunner:
        async def discover_startup_options(self):
            before = {"mode": {"current": "ask", "options": [{"id": "ask"}]},
                      "model": None, "effort": None}
            return before, None, outcome

    caplog.set_level("INFO", logger="uvicorn.error")
    await _log_startup_options(FakeRunner(), Config())
    assert outcome in caplog.text
    assert "before configured mode" in caplog.text
    assert "retry" in caplog.text


def test_snapshot_limits_ids_and_reports_omissions(caplog):
    caplog.set_level("INFO", logger="uvicorn.error")
    options = [{"id": "safe-" + str(i)} for i in range(21)]
    options[1] = {"id": "bad\x1b[31m"}
    options[2] = {"id": "sk-private"}
    options[3] = {"id": "x" * 81}
    snapshot = {"mode": {"source": "legacy_modes", "current": "x" * 81, "options": options},
                "model": None, "effort": None}
    _log_startup_snapshot(snapshot, "current session snapshot", Config(acp={"router_model": "r" * 81}))
    assert "omitted=4" in caplog.text
    assert "current=omitted" in caplog.text
    assert "router alias=omitted" in caplog.text
    assert "sk-private" not in caplog.text
    assert "safe-20" not in caplog.text
    assert "incomplete" in caplog.text


def test_snapshot_distinguishes_default_effort_router_and_current(caplog):
    caplog.set_level("INFO", logger="uvicorn.error")
    options = {"source": "config_options", "current": "low", "options": [{"id": "low"}, {"id": "high"}]}
    snapshot = {"mode": None, "model": {"current": "real-model", "options": [{"id": "real-model"}]},
                "effort": options}
    config = Config(acp={"default_effort": "high", "router_model": "router-alias"})
    _log_startup_snapshot(snapshot, "current session snapshot", config)
    assert "effort current=low" in caplog.text
    assert "default effort available" in caplog.text
    assert "router alias=router-alias" in caplog.text
    assert "router alias conflicts" in caplog.text


@pytest.mark.asyncio
async def test_external_logging_level_is_respected(caplog):
    class FakeRunner:
        async def discover_startup_options(self):
            return {"mode": None, "model": None, "effort": None}, {
                "mode": None, "model": None, "effort": None,
            }, "current"

    caplog.set_level("WARNING", logger="uvicorn.error")
    await _log_startup_options(FakeRunner(), Config())
    assert "ACP options:" not in caplog.text


@pytest.mark.asyncio
async def test_initialize_failure_still_prevents_startup(monkeypatch):
    class FakeRunner:
        def __init__(self, **kwargs):
            pass

        async def start(self):
            raise AcpStdioError("initialization failed", "acp_auth_required")

        async def stop(self):
            pass

    monkeypatch.setattr("acpbox.main.AcpRunner", FakeRunner)
    app = SimpleNamespace(state=SimpleNamespace(config=Config()))
    with pytest.raises(AcpStdioError):
        async with lifespan(app):
            pytest.fail("initialization failure must prevent readiness")
