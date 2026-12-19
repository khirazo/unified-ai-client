"""Content-free HTTP request completion diagnostics."""

import asyncio
import logging
import time
import uuid

from acpbox.acp_stdio import AcpStdioError, diagnostic_request_id

logger = logging.getLogger("acpbox.diagnostics")


def classify_error_code(code: object) -> str:
    """Classify known errors without exposing arbitrary error values."""
    if code == "acp_timeout":
        return "timeout"
    if code in ("invalid_input", "invalid_model", "invalid_effort"):
        return "input_rejected"
    if isinstance(code, str) and code in {
        "acp_agent_error", "acp_auth_required", "acp_eof", "acp_invalid_message",
        "acp_invalid_default_effort", "acp_router_conflict", "acp_selection_unconfirmed",
        "acp_launch_error", "server_error",
    }:
        return "acp_error" if code != "server_error" else "error"
    if code in ("tool_bridge_invalid_response", "tool_bridge_agent_workspace_path"):
        return "tool_rejected"
    return "error"


def _exception_result(exc: BaseException) -> str:
    if isinstance(exc, AcpStdioError):
        result = classify_error_code(exc.code)
        return "acp_error" if result == "error" else result
    if isinstance(exc, BaseExceptionGroup):
        results = {_exception_result(child) for child in exc.exceptions}
        if len(results) == 1:
            return results.pop()
    return "error"


class RequestDiagnostics:
    """Record observed completion for selected endpoints at the ASGI boundary."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        routes = {"/v1/chat/completions": "chat", "/v1/responses": "responses"}
        route = routes.get(scope.get("path")) if scope["type"] == "http" else None
        if route is None or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        request_id = uuid.uuid4().hex
        context_token = diagnostic_request_id.set(request_id)
        started = time.monotonic()
        status = None
        completed = False
        outcome = "error"
        result = "error"
        phase = "before_response"

        async def observe(message):
            nonlocal status, completed
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                completed = True

        try:
            await self.app(scope, receive, observe)
            outcome = "completed" if completed else "incomplete"
            result = scope.get("state", {}).get("diagnostic_result")
            if result is None:
                result = "success" if completed and status is not None and status < 400 else "error"
            if not completed:
                result = "incomplete"
            if result in ("success", "incomplete"):
                phase = "after_response"
        except asyncio.CancelledError:
            outcome = "cancelled"
            result = "cancelled"
            phase = "after_response" if status is not None else "before_response"
            raise
        except Exception as exc:
            result = _exception_result(exc)
            phase = "after_response" if status is not None else "before_response"
            raise
        finally:
            diagnostic_request_id.reset(context_token)
            logger.info(
                "request_complete request_id=%s route=%s status=%s outcome=%s result=%s phase=%s duration_ms=%d",
                request_id, route, status, outcome, result, phase, int((time.monotonic() - started) * 1000),
                extra={"request_id": request_id},
            )
