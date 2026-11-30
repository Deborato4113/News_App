import asyncio
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    """Same body as the Express `/api/health`, but it really pings the database."""
    try:
        await asyncio.wait_for(request.app.state.db.command("ping"), timeout=3)
        connected = True
    except Exception:
        connected = False

    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return JSONResponse(
        {
            "status": "ok" if connected else "degraded",
            "db": "connected" if connected else "disconnected",
            "time": now,
        },
        status_code=200 if connected else 503,
    )
