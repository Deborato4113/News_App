"""Pure ASGI middleware (not BaseHTTPMiddleware), so streaming responses such as the
Ask AI agent's server-sent events are never buffered."""

import json
import re
import time
import uuid

import structlog

from app.logging import get_logger

log = get_logger("nexusai.http")

MAX_BODY_BYTES = 100 * 1024  # same limit as express.json({ limit: '100kb' })
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_QUIET_PATHS = {"/api/health"}  # polled constantly by the host; not worth a log line

# What `helmet()` sent from the Express backend, for a JSON-only API.
SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"content-security-policy", b"default-src 'none'"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"cross-origin-resource-policy", b"same-origin"),
    (b"strict-transport-security", b"max-age=15552000; includeSubDomains"),
]

# The interactive docs page (development only; it is switched off in production) loads Swagger UI
# from a CDN and starts it with an inline script, which `default-src 'none'` would block, leaving
# the page blank. Only that one page gets this looser policy.
DOCS_PATH = "/api/docs"
DOCS_CSP = (
    b"default-src 'none'; "
    b"script-src 'unsafe-inline' https://cdn.jsdelivr.net; "
    b"style-src 'unsafe-inline' https://cdn.jsdelivr.net; "
    b"img-src data: https://fastapi.tiangolo.com https://cdn.jsdelivr.net; "
    b"connect-src 'self'"
)


class RequestContextMiddleware:
    """Gives each request an id (or keeps a safe one sent by the caller), adds the id and the
    security headers to the response, and writes one log line per request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        started = time.perf_counter()
        status = {"code": 500}

        security_headers = SECURITY_HEADERS
        if scope["path"] == DOCS_PATH:
            security_headers = [
                (b"content-security-policy", DOCS_CSP)
                if name == b"content-security-policy"
                else (name, value)
                for name, value in SECURITY_HEADERS
            ]

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-request-id", request_id.encode()),
                    *security_headers,
                ]
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            if scope["path"] not in _QUIET_PATHS:
                log.info(
                    "request",
                    method=scope["method"],
                    path=scope["path"],
                    status=status["code"],
                    duration_ms=round((time.perf_counter() - started) * 1000, 1),
                )
            structlog.contextvars.clear_contextvars()


class BodyLimitMiddleware:
    """Rejects bodies larger than MAX_BODY_BYTES (judged by Content-Length) with a 413."""

    def __init__(self, app, max_bytes: int = MAX_BODY_BYTES):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            length = dict(scope["headers"]).get(b"content-length")
            if length and length.isdigit() and int(length) > self.max_bytes:
                body = b'{"message":"Request body too large"}'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 413,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


class UnhandledErrorMiddleware:
    """Turns any exception no handler dealt with into the usual `{"message": ...}` 500.

    Done here rather than with an `Exception` handler because Starlette runs that one outside
    the CORS middleware, so the browser would hide the message behind a CORS error.
    """

    def __init__(self, app, expose_details: bool = False):
        self.app = app
        self.expose_details = expose_details

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:
            log.error("unhandled_error", method=scope["method"], path=scope["path"], exc_info=exc)
            if started:
                raise  # too late to change the response; let the server close the connection
            # Like the Express backend: never leak internals in production.
            message = (
                (str(exc) or "Internal server error")
                if self.expose_details
                else "Internal server error"
            )
            body = json.dumps({"message": message}).encode()
            await tracking_send(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await tracking_send({"type": "http.response.body", "body": body})
