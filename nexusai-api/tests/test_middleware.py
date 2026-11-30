def test_request_id_is_generated_and_returned(make_client):
    res = make_client().get("/api/health")
    assert len(res.headers["x-request-id"]) == 32


def test_a_safe_request_id_from_the_caller_is_kept(make_client):
    res = make_client().get("/api/health", headers={"X-Request-Id": "abc-123"})
    assert res.headers["x-request-id"] == "abc-123"


def test_an_unsafe_request_id_is_replaced(make_client):
    res = make_client().get("/api/health", headers={"X-Request-Id": "bad id\twith spaces"})
    assert res.headers["x-request-id"] != "bad id\twith spaces"
    assert len(res.headers["x-request-id"]) == 32


def test_docs_page_may_load_swagger_ui_but_the_api_stays_locked_down(make_client):
    client = make_client()
    docs = client.get("/api/docs")
    assert docs.status_code == 200
    csp = docs.headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" in csp
    assert "script-src" in csp
    assert client.get("/api/health").headers["content-security-policy"] == "default-src 'none'"


def test_security_headers_are_sent(make_client):
    res = make_client().get("/api/health")
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["content-security-policy"] == "default-src 'none'"
    assert res.headers["referrer-policy"] == "no-referrer"


def test_oversized_body_is_rejected_with_413(make_client):
    res = make_client().post("/api/health", content=b"x" * (101 * 1024))
    assert res.status_code == 413
    assert res.json() == {"message": "Request body too large"}


def test_cors_allows_only_the_configured_origin(make_client):
    client = make_client()
    ok = client.options(
        "/api/health",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"

    other = client.options(
        "/api/health",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in other.headers
