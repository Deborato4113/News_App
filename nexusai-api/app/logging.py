"""Structured logging: JSON lines in production, readable lines in development.

Every log line carries the request id of the request that produced it (see
`RequestContextMiddleware`), so one request can be followed through the logs.
"""

import logging
import sys

import structlog


def configure_logging(level: str, json_logs: bool) -> None:
    shared = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
    ]
    renderer = (
        structlog.processors.JSONRenderer()
        if json_logs
        else structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())
    )

    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                renderer,
            ],
        )
    )

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)

    # PyMongo logs every connection heartbeat (several lines every ~10 seconds) at DEBUG, which
    # buries everything else in development. Keep its logger at INFO or quieter.
    logging.getLogger("pymongo").setLevel(max(root.level, logging.INFO))

    # The HTTP client logs every outgoing request line at INFO, including the full URL. Google's
    # APIs take the API key in that URL (`?key=...`), so those lines would write the key into
    # the logs. Warnings and errors still get through; successful calls are not logged here
    # (the request log line from our middleware already covers each incoming request).
    for name in ("httpx", "httpx2", "httpcore", "httpcore2"):
        logging.getLogger(name).setLevel(max(root.level, logging.WARNING))

    # uvicorn's own loggers go through the same handler. Its access log is replaced
    # by the request log line from our middleware, so silence the duplicate.
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").handlers = []
    logging.getLogger("uvicorn.access").propagate = False


def get_logger(name: str = "nexusai") -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
