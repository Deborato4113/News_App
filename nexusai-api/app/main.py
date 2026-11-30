import asyncio
from contextlib import asynccontextmanager

import httpx2
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.config import Settings, get_settings
from app.db import create_client, default_database
from app.errors import install_error_handlers
from app.firebase import FirebaseVerifier
from app.indexes import ensure_indexes
from app.logging import configure_logging, get_logger
from app.middleware import BodyLimitMiddleware, RequestContextMiddleware, UnhandledErrorMiddleware
from app.ratelimit import general_limiter
from app.routers import admin, agent, ai, auth, comments, health, library, news, quiz

log = get_logger("nexusai")


def create_app(
    settings: Settings | None = None, db=None, http: httpx2.AsyncClient | None = None
) -> FastAPI:
    """Build the app. Tests pass their own `settings`, a fake `db` and a mock-transport `http`."""
    settings = settings or get_settings()
    configure_logging(settings.effective_log_level, json_logs=settings.is_production)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = None
        if db is None:
            client = create_client(settings)
            app.state.db = default_database(client, settings)
            # Don't crash when the database is down (Render would restart-loop the service and
            # every request would be reset). Log it, start anyway, and let /api/health report 503.
            try:
                await asyncio.wait_for(app.state.db.command("ping"), timeout=8)
                log.info("mongodb_connected", db=app.state.db.name)
                await ensure_indexes(app.state.db)
            except Exception as exc:
                log.error("mongodb_unreachable", error=type(exc).__name__)
        else:
            app.state.db = db
        # One shared HTTP client for Groq and the Google APIs (connection pooling, 30 s timeout).
        own_http = http is None
        app.state.http = http or httpx2.AsyncClient(timeout=30)
        app.state.firebase = FirebaseVerifier(app.state.http, settings.firebase_project_id)
        log.info("server_started", env=settings.app_env, port=settings.port)
        try:
            yield
        finally:
            if own_http:
                await app.state.http.aclose()
            if client is not None:
                await client.close()
            log.info("server_stopped")

    app = FastAPI(
        title="NexusAI API",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/api/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/api/openapi.json",
    )
    app.state.settings = settings

    install_error_handlers(app)

    # The last one added is the outermost: request context wraps everything, so even a rejected
    # body or a CORS preflight gets a request id and a log line. The catch-all sits innermost,
    # so the 500 it sends still passes through CORS and the other middleware.
    app.add_middleware(UnhandledErrorMiddleware, expose_details=not settings.is_production)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.client_url],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(RequestContextMiddleware)

    # Every /api route shares the broad 300-requests-per-15-minutes limit, as in Express.
    api = dict(prefix="/api", dependencies=[Depends(general_limiter)])
    app.include_router(health.router, **api)
    app.include_router(auth.router, **api)
    app.include_router(ai.router, **api)
    app.include_router(agent.router, **api)
    app.include_router(quiz.router, **api)
    app.include_router(comments.router, **api)
    app.include_router(library.router, **api)
    app.include_router(news.router, **api)
    app.include_router(admin.router, **api)
    return app
