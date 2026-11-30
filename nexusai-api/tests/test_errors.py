from pydantic import BaseModel, field_validator
from pymongo.errors import ServerSelectionTimeoutError

from app.errors import ApiError
from tests.conftest import make_settings


class Signup(BaseModel):
    email: str
    password: str

    @field_validator("password")
    @classmethod
    def strong(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v


def signup(body: Signup):
    return {"ok": True}


def forbidden():
    raise ApiError(403, "Admin access required")


def boom():
    raise RuntimeError("secret internal detail")


def db_down():
    raise ServerSelectionTimeoutError("no servers")


ROUTES = [
    ("/api/_signup", signup, ["POST"]),
    ("/api/_forbidden", forbidden, ["GET"]),
    ("/api/_boom", boom, ["GET"]),
    ("/api/_db", db_down, ["GET"]),
]


def test_validation_errors_use_the_express_shape(make_client):
    res = make_client(routes=ROUTES).post(
        "/api/_signup", json={"email": "a@b.co", "password": "short"}
    )
    assert res.status_code == 400
    assert res.json() == {
        "message": "Validation failed",
        "errors": [{"field": "password", "message": "Password must be at least 8 characters"}],
    }


def test_missing_field_is_reported_by_name(make_client):
    res = make_client(routes=ROUTES).post("/api/_signup", json={"password": "longenough"})
    assert res.status_code == 400
    assert res.json()["errors"][0]["field"] == "email"


def test_api_error_returns_message_only(make_client):
    res = make_client(routes=ROUTES).get("/api/_forbidden")
    assert res.status_code == 403
    assert res.json() == {"message": "Admin access required"}


def test_unknown_route_is_404_with_message(make_client):
    res = make_client().get("/api/nope")
    assert res.status_code == 404
    assert res.json() == {"message": "Not found"}


def test_wrong_method_is_405_with_message(make_client):
    res = make_client().post("/api/health")
    assert res.status_code == 405
    assert "message" in res.json()


def test_unhandled_error_hides_details_in_production(make_client):
    client = make_client(make_settings(app_env="production"), routes=ROUTES)
    res = client.get("/api/_boom")
    assert res.status_code == 500
    assert res.json() == {"message": "Internal server error"}


def test_unhandled_error_shows_details_in_development(make_client):
    res = make_client(routes=ROUTES).get("/api/_boom")
    assert res.status_code == 500
    assert res.json() == {"message": "secret internal detail"}


def test_unhandled_error_still_carries_cors_headers(make_client):
    # Without this the browser reports a CORS failure and the app never sees the message.
    res = make_client(routes=ROUTES).get("/api/_boom", headers={"Origin": "http://localhost:5173"})
    assert res.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_database_outage_is_a_503_not_a_crash(make_client):
    res = make_client(routes=ROUTES).get("/api/_db")
    assert res.status_code == 503
    assert "database" in res.json()["message"].lower()
