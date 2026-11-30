"""In-memory rate limiting, the same idea as express-rate-limit's default memory store.

Counts live in this process only, which matches how the Express service ran (one instance on
Render). If the API is ever scaled to several instances, swap the store for Redis or MongoDB.
"""

import math
import time
from collections import defaultdict, deque
from collections.abc import Callable

from fastapi import Request

from app.errors import ApiError


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


class RateLimiter:
    """Allow `limit` requests per `window_seconds` for each key (default: the client IP).

    Use an instance as a FastAPI dependency: `Depends(limiter)`. `/api/*` limiters are skipped
    when APP_ENV is "test", like the Express limiters are under NODE_ENV=test.
    """

    def __init__(
        self,
        limit: int,
        window_seconds: float,
        message: str,
        key: Callable[[Request], str] = client_ip,
        *,
        clock: Callable[[], float] = time.monotonic,
        skip_in_tests: bool = True,
        count_only_failures: bool = False,
    ):
        self.limit = limit
        self.window = window_seconds
        self.message = message
        self.key = key
        self.clock = clock
        self.skip_in_tests = skip_in_tests
        self.count_only_failures = count_only_failures
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> tuple[bool, int, int]:
        """Record one hit. Returns (allowed, remaining, seconds_until_reset)."""
        now = self.clock()
        hits = self._hits[key]
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False, 0, max(1, math.ceil(self.window - (now - hits[0])))
        hits.append(now)
        return True, self.limit - len(hits), max(1, math.ceil(self.window - (now - hits[0])))

    def refund(self, key: str) -> None:
        """Take back the most recent hit (a request that turned out to be a success)."""
        hits = self._hits.get(key)
        if hits:
            hits.pop()

    async def __call__(self, request: Request) -> None:
        settings = request.app.state.settings
        if self.skip_in_tests and settings.app_env.lower() == "test":
            return
        key = self.key(request)
        allowed, _, reset = self.check(key)
        if allowed and self.count_only_failures:
            # Like express-rate-limit's skipSuccessfulRequests: only failed attempts (a wrong
            # password, a bad body) use up the allowance. The route calls `succeeded(request)`
            # once it has worked, which gives the hit back.
            request.state.rate_limit_refund = lambda: self.refund(key)
        if not allowed:
            raise ApiError(429, self.message, headers={"Retry-After": str(reset)})


def succeeded(request: Request) -> None:
    """Tell a count-only-failures limiter that this request succeeded."""
    refund = getattr(request.state, "rate_limit_refund", None)
    if refund:
        refund()


def user_key(request: Request) -> str:
    """Key by the logged-in user (set by the auth dependency), falling back to the IP."""
    return getattr(request.state, "user_id", None) or client_ip(request)


# 300 requests / 15 min per IP on everything under /api.
general_limiter = RateLimiter(300, 15 * 60, "Too many requests. Please try again later.")
# AI endpoints call paid third-party APIs: 20 requests / 5 min per IP.
ai_limiter = RateLimiter(
    20, 5 * 60, "Too many AI requests. Please slow down and try again shortly."
)
# The Ask NexusAI agent: one question can cost up to ~5 model calls plus tool work, so it has a
# much tighter budget, kept per logged-in user (a shared campus IP must not throttle everyone).
agent_limiter = RateLimiter(
    8,
    10 * 60,
    "You are asking too fast. Please wait a few minutes before asking NexusAI again.",
    key=user_key,
)
# Login, signup, password reset and account deletion: the brute-force target. Only failed
# attempts count, so signing in normally never uses up the allowance.
auth_limiter = RateLimiter(
    10,
    15 * 60,
    "Too many login attempts. Please try again in 15 minutes.",
    count_only_failures=True,
)
