import time

import jwt

from app.auth import create_token
from tests.conftest import TEST_SECRET, auth_header, make_settings


def _client(make_client):
    # Any /api/ai route does: auth runs before validation, so an empty body is fine here.
    return make_client(make_settings())


def test_missing_token_is_401(make_client):
    r = _client(make_client).post("/api/ai/summarize", json={})
    assert r.status_code == 401
    assert r.json() == {"message": "Not authenticated"}


def test_non_bearer_header_is_401(make_client):
    r = _client(make_client).post(
        "/api/ai/summarize", json={}, headers={"Authorization": "Basic abc"}
    )
    assert r.status_code == 401


def test_garbage_token_is_invalid(make_client):
    r = _client(make_client).post(
        "/api/ai/summarize", json={}, headers={"Authorization": "Bearer nope"}
    )
    assert r.status_code == 401
    assert r.json() == {"message": "Invalid or expired token"}


def test_token_signed_with_another_secret_is_invalid(make_client):
    r = _client(make_client).post(
        "/api/ai/summarize",
        json={},
        headers=auth_header(secret="someone-elses-secret-someone-elses-secret"),
    )
    assert r.json() == {"message": "Invalid or expired token"}


def test_expired_token_is_invalid(make_client):
    token = jwt.encode({"id": "u1", "exp": int(time.time()) - 10}, TEST_SECRET, "HS256")
    r = _client(make_client).post(
        "/api/ai/summarize", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert r.json() == {"message": "Invalid or expired token"}


def test_token_without_an_id_is_invalid(make_client):
    token = jwt.encode({"sub": "u1"}, TEST_SECRET, "HS256")
    r = _client(make_client).post(
        "/api/ai/summarize", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert r.json() == {"message": "Invalid or expired token"}


def test_valid_token_reaches_validation(make_client):
    r = _client(make_client).post("/api/ai/summarize", json={}, headers=auth_header())
    assert r.status_code == 400
    assert r.json()["message"] == "Validation failed"


def test_tokens_match_the_express_payload_shape():
    payload = jwt.decode(create_token("abc", TEST_SECRET), TEST_SECRET, algorithms=["HS256"])
    assert payload["id"] == "abc"
    assert payload["exp"] - payload["iat"] == 7 * 24 * 3600
