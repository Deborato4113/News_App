from datetime import UTC, datetime, timedelta

from bson import ObjectId

from app.routers.quiz import _parse_limit, compute_quiz_stats
from tests.conftest import FakeDb, auth_header

ME = ObjectId()
OTHER = ObjectId()


def headers(user=ME):
    return auth_header(user_id=str(user))


def attempt(user, region, score, total, created):
    return {"_id": ObjectId(), "user": user, "region": region, "score": score, "total": total,
            "createdAt": created, "updatedAt": created, "__v": 0}  # fmt: skip


# ── POST /api/quiz/attempts ─────────────────────────────────────────────────────────────
def test_requires_login(make_client):
    client = make_client()
    assert client.post("/api/quiz/attempts", json={}).status_code == 401
    assert client.get("/api/quiz/attempts").status_code == 401
    assert client.get("/api/quiz/stats").status_code == 401


def test_records_an_attempt_and_returns_it_like_express_did(make_client):
    db = FakeDb()
    client = make_client(db=db)
    r = client.post(
        "/api/quiz/attempts",
        json={"region": " Mumbai ", "score": 3, "total": "5"},
        headers=headers(),
    )
    assert r.status_code == 201
    body = r.json()
    assert body["region"] == "mumbai" and body["score"] == 3 and body["total"] == 5
    assert body["user"] == str(ME) and body["__v"] == 0
    assert len(body["_id"]) == 24
    assert body["createdAt"].endswith("Z") and body["createdAt"] == body["updatedAt"]
    stored = db["quizattempts"].docs[0]
    assert stored["user"] == ME and isinstance(stored["createdAt"], datetime)


def test_validates_the_attempt(make_client):
    client = make_client()

    def post(body):
        return client.post("/api/quiz/attempts", json=body, headers=headers())

    r = post({"region": "mumbai", "score": 6, "total": 5})
    assert r.status_code == 400
    assert r.json()["errors"] == [
        {"field": "score", "message": "score cannot be greater than total"}
    ]
    assert post({"region": "mumbai", "score": 0, "total": 0}).status_code == 400
    assert post({"region": "mumbai", "score": -1, "total": 5}).status_code == 400
    assert post({"region": "m", "score": 1, "total": 5}).status_code == 400
    assert post({"region": "mumbai", "score": 5, "total": 5}).status_code == 201
    assert post({}).json()["errors"] == [
        {"field": "region", "message": "Required"},
        {"field": "total", "message": "Required"},
        {"field": "score", "message": "Required"},
    ]


# ── GET /api/quiz/attempts ──────────────────────────────────────────────────────────────
def history_db():
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = [attempt(ME, f"r{i}", 1, 5, now - timedelta(days=i)) for i in range(30)]
    return FakeDb(quizattempts=rows + [attempt(OTHER, "secret", 5, 5, now)])


def test_history_is_the_users_own_newest_first_and_defaults_to_20(make_client):
    r = make_client(db=history_db()).get("/api/quiz/attempts", headers=headers())
    attempts = r.json()["attempts"]
    assert len(attempts) == 20
    assert attempts[0]["region"] == "r0"
    assert all(a["user"] == str(ME) for a in attempts)


def test_history_limit_is_clamped(make_client):
    client = make_client(db=history_db())

    def count(query):
        return len(client.get(f"/api/quiz/attempts{query}", headers=headers()).json()["attempts"])

    assert count("?limit=5") == 5
    assert count("?limit=500") == 30
    assert count("?limit=0") == 20
    assert count("?limit=abc") == 20
    assert count("?limit=-3") == 1


def test_parse_limit_matches_the_javascript_rules():
    assert [_parse_limit(x) for x in (None, "", "7", "7.9", "0", "x", "999", "-5")] == [
        20, 20, 7, 7, 20, 20, 100, 1,
    ]  # fmt: skip


# ── stats ───────────────────────────────────────────────────────────────────────────────
def test_stats_with_no_attempts(make_client):
    r = make_client().get("/api/quiz/stats", headers=headers())
    assert r.json() == {
        "totalAttempts": 0,
        "bestScorePct": 0,
        "averagePct": 0,
        "currentStreak": 0,
        "longestStreak": 0,
    }


def test_stats_endpoint_uses_only_the_users_attempts(make_client):
    r = make_client(db=history_db()).get("/api/quiz/stats", headers=headers())
    body = r.json()
    assert body["totalAttempts"] == 30
    assert body["bestScorePct"] == 20 and body["averagePct"] == 20
    assert body["currentStreak"] == 30


TODAY = datetime(2026, 11, 29, 15, 0, tzinfo=UTC)


def stats(*days_ago, scores=(1, 5)):
    rows = [
        {"score": scores[0], "total": scores[1], "createdAt": TODAY - timedelta(days=d)}
        for d in days_ago
    ]
    return compute_quiz_stats(rows, today=TODAY)


def test_best_and_average_round_half_up():
    rows = [
        {"score": 1, "total": 2, "createdAt": TODAY},  # 50%
        {"score": 1, "total": 3, "createdAt": TODAY},  # 33.3%
        {"score": 3, "total": 4, "createdAt": TODAY},  # 75%
    ]
    out = compute_quiz_stats(rows, today=TODAY)
    assert out["bestScorePct"] == 75 and out["averagePct"] == 53


def test_streak_counts_consecutive_days_ending_today():
    assert stats(0, 1, 2)["currentStreak"] == 3


def test_streak_survives_a_day_with_no_attempt_yet_today():
    assert stats(1, 2)["currentStreak"] == 2


def test_streak_is_zero_when_the_last_attempt_was_two_or_more_days_ago():
    assert stats(2, 3)["currentStreak"] == 0


def test_many_attempts_on_one_day_count_as_one_day():
    assert stats(0, 0, 0, 1)["currentStreak"] == 2


def test_longest_streak_can_be_in_the_past():
    out = stats(0, 5, 6, 7, 8, 20)
    assert out["currentStreak"] == 1 and out["longestStreak"] == 4


def test_a_single_attempt_is_a_streak_of_one_day():
    assert stats(0)["longestStreak"] == 1
