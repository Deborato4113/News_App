from app.ratelimit import RateLimiter
from tests.conftest import auth_header, make_settings


def test_blocks_after_the_limit_and_frees_up_after_the_window():
    now = [0.0]
    limiter = RateLimiter(2, 10, "slow down", clock=lambda: now[0])
    assert limiter.check("a")[0] is True
    assert limiter.check("a")[0] is True
    allowed, remaining, reset = limiter.check("a")
    assert (allowed, remaining) == (False, 0)
    assert reset == 10
    now[0] = 10.0
    assert limiter.check("a")[0] is True


def test_keys_are_counted_separately():
    limiter = RateLimiter(1, 60, "slow down")
    assert limiter.check("a")[0] is True
    assert limiter.check("b")[0] is True
    assert limiter.check("a")[0] is False


def test_remaining_counts_down():
    limiter = RateLimiter(3, 60, "x")
    assert [limiter.check("k")[1] for _ in range(3)] == [2, 1, 0]


def test_ai_routes_return_429_with_retry_after(make_client):
    # app_env is not "test" here, so the limiter is live.
    from app.ratelimit import ai_limiter

    ai_limiter._hits.clear()
    client = make_client(make_settings(app_env="development"))
    statuses = [
        client.post("/api/ai/summarize", json={}, headers=auth_header()).status_code
        for _ in range(21)
    ]
    ai_limiter._hits.clear()
    assert statuses[:20] == [400] * 20
    assert statuses[20] == 429


def test_429_body_and_header(make_client):
    from app.ratelimit import ai_limiter

    ai_limiter._hits.clear()
    client = make_client(make_settings(app_env="development"))
    for _ in range(20):
        client.post("/api/ai/summarize", json={}, headers=auth_header())
    r = client.post("/api/ai/summarize", json={}, headers=auth_header())
    ai_limiter._hits.clear()
    assert r.json() == {"message": "Too many AI requests. Please slow down and try again shortly."}
    assert int(r.headers["retry-after"]) > 0


def test_limiters_are_skipped_in_the_test_environment(make_client):
    client = make_client()
    codes = {client.get("/api/health").status_code for _ in range(5)}
    assert codes == {200}
