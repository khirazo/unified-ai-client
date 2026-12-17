"""Content-free HTTP request completion diagnostics."""

import asyncio
import logging
import time
import uuid

logger = logging.getLogger("acpbox.diagnostics")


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
        started = time.monotonic()
        status = None
        completed = False
        outcome = "error"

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
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            logger.info(
                "request_complete request_id=%s route=%s status=%s outcome=%s duration_ms=%d",
                request_id, route, status, outcome, int((time.monotonic() - started) * 1000),
                extra={"request_id": request_id},
            )
