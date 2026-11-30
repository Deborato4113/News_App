"""Error responses in the same shape the Express backend used.

The React app reads `error.response.data.message` (and, for form errors,
`errors[].field` / `errors[].message`), so these handlers replace FastAPI's
default `{"detail": ...}` bodies:

    {"message": "Not authenticated"}
    {"message": "Validation failed", "errors": [{"field": "email", "message": "..."}]}
"""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pymongo.errors import AutoReconnect
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.logging import get_logger

log = get_logger("nexusai.errors")


class ApiError(Exception):
    """Raise from any route or dependency to return `{"message": message}` with `status_code`."""

    def __init__(self, status_code: int, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.headers = headers


def _clean_validation_message(msg: str) -> str:
    # Pydantic prefixes messages raised from validators with "Value error, ".
    msg = msg.removeprefix("Value error, ")
    # Zod said "Required" for a missing field; keep that wording for the React forms.
    return "Required" if msg == "Field required" else msg


def _field_path(loc: tuple) -> str:
    # loc looks like ("body", "address", 0, "city"); the client wants "address.0.city".
    parts = [str(p) for p in loc if p not in ("body", "query", "path")]
    return ".".join(parts)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            {"message": exc.message}, status_code=exc.status_code, headers=exc.headers
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # A validator may report several problems at once, one per line (the password rules do):
        # each becomes its own entry, like Zod's list of issues.
        errors = [
            {"field": _field_path(e["loc"]), "message": line}
            for e in exc.errors()
            for line in _clean_validation_message(e["msg"]).split("\n")
        ]
        return JSONResponse({"message": "Validation failed", "errors": errors}, status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = "Not found" if exc.status_code == 404 else str(exc.detail)
        return JSONResponse({"message": message}, status_code=exc.status_code, headers=exc.headers)

    # ServerSelectionTimeoutError is a subclass of AutoReconnect, so this covers both.
    @app.exception_handler(AutoReconnect)
    async def _db_unavailable(request: Request, exc: Exception) -> JSONResponse:
        log.error("database_unavailable", path=request.url.path, error=type(exc).__name__)
        return JSONResponse(
            {"message": "The database is temporarily unavailable. Please try again shortly."},
            status_code=503,
        )
