from tests.conftest import FakeDb


def test_health_ok_when_database_answers(make_client):
    res = make_client().get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["db"] == "connected"
    assert body["time"].endswith("Z")


def test_health_reports_503_when_database_is_down(make_client):
    res = make_client(db=FakeDb(healthy=False)).get("/api/health")
    assert res.status_code == 503
    assert res.json()["status"] == "degraded"
    assert res.json()["db"] == "disconnected"
