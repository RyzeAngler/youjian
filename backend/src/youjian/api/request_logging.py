"""Correlate API requests with internal work without recording bodies or raw URLs."""

import logging
from time import monotonic
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from youjian.observability import event, log_context, use_logger


class RequestLogging:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/v1/"):
            await self.app(scope, receive, send)
            return

        request_id = str(uuid4())
        status = 500

        async def send_response(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        started = monotonic()
        with use_logger(scope["app"].state.system_logger), log_context(request_id=request_id):
            try:
                await self.app(scope, receive, send_response)
            finally:
                method = scope["method"]
                if method != "GET" or status >= 400:
                    event(
                        "http.request",
                        level=logging.WARNING if status >= 400 else logging.INFO,
                        method=method
                        if method in {"POST", "PATCH", "GET", "PUT", "DELETE", "HEAD"}
                        else "other",
                        route=getattr(scope.get("route"), "path", "unmatched"),
                        status=status,
                        duration_ms=round((monotonic() - started) * 1000),
                    )
