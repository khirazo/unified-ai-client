"""FastAPI app: ACP process pool per uvicorn worker, OpenAI-compatible routes."""

import inspect
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from acpbox.acp_stdio import AcpRunner, AcpRunnerPool, AcpStdioError
from acpbox.config import Config
from acpbox.diagnostics import classify_error_code
from acpbox.errors import register_openai_validation_handler
from acpbox.routes import agent_config, chat, models, responses

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
startup_logger = logging.getLogger("uvicorn.error")


def _safe_option_id(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 80:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*", value):
        return None
    if re.search(r"(?i)(?:sk-|bearer|token|password|secret|api[-_]?key)", value):
        return None
    return value


def _log_startup_snapshot(snapshot: dict, label: str, config: Config) -> None:
    startup_logger.info("ACP options: %s", label)
    for category in ("mode", "model", "effort"):
        option = snapshot.get(category)
        if not option:
            startup_logger.info("ACP options: %s not reported or unavailable", category)
            continue
        entries = option.get("options", [])
        safe = [_safe_option_id(item.get("id")) for item in entries[:20]]
        shown = [value for value in safe if value is not None]
        omitted = len(entries) - len(shown)
        reported_current = option.get("current")
        current = (_safe_option_id(reported_current) or "omitted") if reported_current is not None else "unavailable"
        startup_logger.info("ACP options: %s current=%s choices=%s omitted=%d source=%s",
                            category, current, ",".join(shown), omitted,
                            "legacy_modes" if option.get("source") == "legacy_modes" else "config_options")
        if omitted:
            startup_logger.info("ACP options: %s choice list is incomplete", category)
    if config.acp.router_model is not None:
        alias = _safe_option_id(config.acp.router_model) or "omitted"
        startup_logger.info("ACP options: configured router alias=%s", alias)
        if snapshot.get("model") is not None:
            startup_logger.warning("ACP options: router alias conflicts with model selector")
    if config.acp.default_effort is not None:
        effort = snapshot.get("effort")
        if effort is None:
            comparison = "unknown"
        elif config.acp.default_effort in [item["id"] for item in effort.get("options", [])]:
            comparison = "available"
        else:
            comparison = "not listed"
        startup_logger.info("ACP options: configured default effort %s for this snapshot", comparison)
    startup_logger.info("ACP options: mode uses acp.mode; model uses request model; effort uses "
                        "reasoning_effort or reasoning.effort; default uses acp.default_effort")
    startup_logger.info("ACP options: effort choices apply only to the current model snapshot")


async def _log_startup_options(runner: AcpRunnerPool, config: Config) -> None:
    started = time.monotonic()
    startup_logger.info("ACP options: discovery started")
    try:
        before, after, outcome = await runner.discover_startup_options()
    except AcpStdioError as exc:
        code = exc.code
        category = code if code in {"acp_timeout", "acp_eof", "acp_auth_required"} else "agent_error"
        startup_logger.warning("ACP options: discovery failed (%s); check agent authentication, command and "
                               "workspace; retry or query capabilities (%.1f s)", category,
                               time.monotonic() - started)
        return
    if after is None:
        _log_startup_snapshot(before, "before configured mode; applied options unknown", config)
        if outcome == "invalid_mode":
            startup_logger.warning("ACP options: configured mode unavailable; check acp.mode")
        else:
            category = outcome if outcome in {"acp_timeout", "acp_eof", "acp_auth_required",
                                               "acp_agent_error", "acp_selection_unconfirmed"} else "agent_error"
            startup_logger.warning("ACP options: mode selection failed (%s); check authentication and acp.mode; "
                                   "retry or query capabilities", category)
        startup_logger.info("ACP options: discovery incomplete (%.1f s)", time.monotonic() - started)
        return
    else:
        _log_startup_snapshot(after, "current session snapshot", config)
    startup_logger.info("ACP options: discovery complete (%.1f s)", time.monotonic() - started)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Start the configured ACP pool for this worker and stop it on shutdown."""
    config = app.state.config
    runner = AcpRunnerPool([
        AcpRunner(
            command=config.acp.command,
            env=config.acp.env,
            workspace=config.acp.workspace,
            stderr_mode=config.acp.stderr,
            stderr_pipe_split=config.acp.stderr_pipe_split,
            permission_policy=config.acp.permission_policy,
            mode=config.acp.mode,
            default_effort=config.acp.default_effort,
            router_model=config.acp.router_model,
        )
        for _ in range(config.acp.processes)
    ])
    try:
        await runner.start()
    except AcpStdioError as e:
        logger.error("ACP agent failed to start: %s", e)
        raise
    app.state.runner = runner
    try:
        if config.acp.log_startup_options:
            await _log_startup_options(runner, config)
        yield
    finally:
        await runner.stop()
        app.state.runner = None


def create_app(config_path: str | None = None) -> FastAPI:
    """Create FastAPI application and load config from ACPBOX_CONFIG_PATH or config_path."""
    config = Config.load(config_path)
    app = FastAPI(
        title="ACP OpenAI API Gateway",
        description="OpenAI-compatible API that translates to Agent Client Protocol (ACP) over stdio.",
        lifespan=lifespan,
    )
    from acpbox.diagnostics import RequestDiagnostics

    app.add_middleware(RequestDiagnostics)
    app.state.config = config

    @app.exception_handler(HTTPException)
    async def openai_style_http_exception(request: Request, exc: HTTPException):
        """Return OpenAI-style error body: { \"error\": { \"code\", \"message\" } }."""
        detail = exc.detail
        if isinstance(detail, dict):
            result = classify_error_code(detail.get("code"))
            if isinstance(exc.__cause__, AcpStdioError) and result == "error":
                result = "acp_error"
            request.scope.setdefault("state", {})["diagnostic_result"] = result
        if isinstance(detail, dict) and "message" in detail:
            return JSONResponse(
                status_code=exc.status_code,
                content={"error": detail},
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": "api_error", "message": str(detail)}},
        )

    register_openai_validation_handler(app)

    app.include_router(models.router)
    app.include_router(chat.router)
    app.include_router(responses.router_responses)
    app.include_router(responses.router_sessions)
    app.include_router(agent_config.router)

    return app


def _uvicorn_extra_kwargs(config: Config) -> dict[str, Any]:
    """Build optional uvicorn.run keyword args that exist in the installed uvicorn version."""
    import uvicorn

    out: dict[str, Any] = {}
    sig = inspect.signature(uvicorn.run)
    if "threads" in sig.parameters:
        out["threads"] = config.gateway.threads
    return out


def run(config_path: str | None = None) -> None:
    """Load config and run uvicorn. Used by __main__ and the acpbox CLI."""
    if config_path is not None:
        os.environ["ACPBOX_CONFIG_PATH"] = str(Path(config_path).resolve())

    config = Config.load(None)
    import uvicorn

    extra = _uvicorn_extra_kwargs(config)
    if config.gateway.threads != 1 and "threads" not in extra:
        logger.warning(
            "ACPBOX_GATEWAY_THREADS=%s is ignored: this uvicorn has no threads= argument (ASGI uses asyncio).",
            config.gateway.threads,
        )

    if config.gateway.workers > 1:
        uvicorn.run(
            "acpbox.main:create_app",
            factory=True,
            host=config.gateway.host,
            port=config.gateway.port,
            workers=config.gateway.workers,
            **extra,
        )
    else:
        app = create_app(None)
        uvicorn.run(
            app,
            host=config.gateway.host,
            port=config.gateway.port,
            **extra,
        )


if __name__ == "__main__":
    run()
