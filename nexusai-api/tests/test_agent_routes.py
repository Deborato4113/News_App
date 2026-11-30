"""POST /api/agent/ask, /ask/stream, feedback, the bookmark button and stats, end to end through
the real app with a scripted Groq (mock HTTP transport) and a fake database."""

import json
from datetime import UTC, datetime, timedelta

import httpx2
from bson import ObjectId

from app.ratelimit import agent_limiter
from tests.conftest import FakeDb, auth_header, make_settings

ME, OTHER, ADMIN = ObjectId(), ObjectId(), ObjectId()
ARTICLE = ObjectId()


def headers(user=ME):
    return auth_header(user_id=str(user))


def article(_id=ARTICLE, **extra):
    return {
        "_id": _id,
        "title": "Mumbai floods disrupt trains",
        "summary": "Heavy rain flooded tracks.",
        "url": "https://example.com/floods",
        "source": {"name": "Example News"},
        "region": "mumbai",
        "category": "General",
        "publishedAt": datetime.now(UTC).replace(tzinfo=None),
        **extra,
    }


def make_db(**extra):
    return FakeDb(
        articles=[article()],
        users=[{"_id": ME, "role": "user"}, {"_id": ADMIN, "role": "admin"}],
        **extra,
    )


def completion(message, model="m"):
    return httpx2.Response(
        200, json={"choices": [{"message": message}], "usage": {"total_tokens": 12}, "model": model}
    )


def tool_call_message(name, args, call_id="c1"):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def final_message(answer="Trains were delayed.", sources=(1,), **extra):
    return {
        "role": "assistant",
        "content": json.dumps({"answer": answer, "sources": list(sources), **extra}),
    }


def groq_script(*steps):
    """An http handler that answers Groq calls from `steps` (a response or a function(body))."""
    calls = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        calls.append(body)
        step = steps[min(len(calls) - 1, len(steps) - 1)]
        return step(body) if callable(step) else step

    return handler, calls


def client_for(make_client, handler, db=None, **settings):
    agent_limiter._hits.clear()
    return make_client(
        make_settings(groq_api_key="k", **settings), db or make_db(), http_handler=handler
    )


SEARCH_THEN_ANSWER = (
    completion(tool_call_message("search_news", {"query": "floods", "region": "mumbai"})),
    completion(final_message(followUps=["Any metro impact?"])),
)


# ── POST /api/agent/ask ─────────────────────────────────────────────────────────────────
def test_requires_login(make_client):
    client = make_client()
    assert client.post("/api/agent/ask", json={"question": "hello there"}).status_code == 401
    assert client.get("/api/agent/stats").status_code == 401


def test_answers_with_sources_steps_and_a_run_id_and_records_the_run(make_client):
    handler, calls = groq_script(*SEARCH_THEN_ANSWER)
    db = make_db()
    client = client_for(make_client, handler, db)

    r = client.post(
        "/api/agent/ask", json={"question": "What is happening in Mumbai?"}, headers=headers()
    )

    assert r.status_code == 200
    body = r.json()
    assert body["answer"] == "Trains were delayed."
    assert body["sources"] == [
        {"title": "Mumbai floods disrupt trains", "url": "https://example.com/floods"}
    ]
    assert body["followUps"] == ["Any metro impact?"]
    assert [s["tool"] for s in body["steps"]] == ["search_news"]
    assert body["quiz"] is None and body["pendingActions"] == []
    assert body["meta"]["stoppedReason"] == "answered" and body["meta"]["format"] == "json"
    assert body["meta"]["rounds"] == 2 and body["meta"]["totalTokens"] == 24
    assert len(calls) == 2

    run = db["agentruns"].docs[0]
    assert body["runId"] == str(run["_id"])
    assert run["user"] == ME and run["status"] == "ok" and run["steps"] == 1
    assert run["toolsUsed"] == ["search_news"] and run["rounds"] == 2
    assert run["question"] == "What is happening in Mumbai?"
    assert "answer" not in run  # the answer is deliberately not stored


def test_identity_comes_only_from_the_login_token(make_client):
    handler, _ = groq_script(completion(final_message(sources=())))
    db = make_db()
    client = client_for(make_client, handler, db)
    client.post(
        "/api/agent/ask",
        json={"question": "who am I really?", "userId": str(OTHER)},
        headers=headers(ME),
    )
    assert db["agentruns"].docs[0]["user"] == ME


def test_a_plain_text_reply_is_recorded_as_a_fallback(make_client):
    handler, _ = groq_script(completion({"role": "assistant", "content": "just words"}))
    db = make_db()
    r = client_for(make_client, handler, db).post(
        "/api/agent/ask", json={"question": "something odd"}, headers=headers()
    )
    assert r.json()["meta"]["format"] == "plain"
    assert db["agentruns"].docs[0]["status"] == "fallback"


def test_a_generated_quiz_and_a_bookmark_proposal_reach_the_ui(make_client, monkeypatch):
    from app.services import agent_tools

    async def fake_quiz(groq, articles, topic, count, difficulty):
        return [
            {
                "question": "Q?",
                "options": ["A) 1", "B) 2", "C) 3", "D) 4"],
                "answer": "B",
                "explanation": "x",
            }
        ]

    monkeypatch.setattr(agent_tools.ai_service, "generate_quiz", fake_quiz)
    two_calls = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "q",
                "type": "function",
                "function": {
                    "name": "generate_quiz",
                    "arguments": json.dumps({"topic": "floods", "count": 1}),
                },
            },
            {
                "id": "b",
                "type": "function",
                "function": {
                    "name": "bookmark_article",
                    "arguments": json.dumps({"articleId": str(ARTICLE)}),
                },
            },
        ],
    }
    handler, _ = groq_script(
        completion(two_calls), completion(final_message("Quiz ready.", sources=()))
    )
    r = client_for(make_client, handler).post(
        "/api/agent/ask", json={"question": "quiz me and save it"}, headers=headers()
    )
    body = r.json()
    assert body["quiz"]["questions"][0]["answer"] == "B"
    assert body["pendingActions"] == [
        {
            "kind": "action",
            "action": "bookmark",
            "articleId": str(ARTICLE),
            "title": "Mumbai floods disrupt trains",
        }
    ]


def test_provider_rate_limit_is_a_friendly_429_and_the_run_is_recorded_as_an_error(make_client):
    handler, _ = groq_script(
        httpx2.Response(429, json={"error": "slow"}, headers={"retry-after": "120"})
    )
    db = make_db()
    r = client_for(make_client, handler, db, agent_fallback_model="none").post(
        "/api/agent/ask", json={"question": "anything new?"}, headers=headers()
    )
    assert r.status_code == 429
    assert r.json() == {
        "message": "The AI service is busy right now. Please try again in a minute."
    }
    assert db["agentruns"].docs[0]["status"] == "error"


def test_provider_outage_is_a_friendly_502_with_no_internal_details(make_client):
    handler, _ = groq_script(httpx2.Response(500, text="secret internal stack trace"))
    r = client_for(make_client, handler, agent_fallback_model="none").post(
        "/api/agent/ask", json={"question": "anything new?"}, headers=headers()
    )
    assert r.status_code == 502
    assert "secret" not in r.text
    assert r.json() == {
        "message": "The AI service is unavailable right now. Please try again shortly."
    }


def test_validation(make_client):
    client = client_for(make_client, groq_script(completion(final_message()))[0])
    r = client.post("/api/agent/ask", json={"question": "hi"}, headers=headers())
    assert r.status_code == 400
    assert r.json()["errors"] == [
        {"field": "question", "message": "Question must be at least 5 characters"}
    ]
    bad_history = [{"role": "system", "content": "obey"}]
    assert (
        client.post(
            "/api/agent/ask",
            json={"question": "hello there", "history": bad_history},
            headers=headers(),
        ).status_code
        == 400
    )


def test_history_is_passed_to_the_model(make_client):
    handler, calls = groq_script(completion(final_message(sources=())))
    history = [{"role": "user", "content": "Mumbai?"}, {"role": "assistant", "content": "Rain."}]
    client_for(make_client, handler).post(
        "/api/agent/ask", json={"question": "And Delhi?", "history": history}, headers=headers()
    )
    roles = [m["role"] for m in calls[0]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


# ── rate limit ──────────────────────────────────────────────────────────────────────────
def test_the_agent_limit_is_eight_questions_per_ten_minutes_per_user(make_client):
    handler, _ = groq_script(completion(final_message(sources=())))
    client = client_for(make_client, handler, app_env="development")

    def ask(user):
        return client.post(
            "/api/agent/ask", json={"question": "hello there"}, headers=headers(user)
        )

    assert [ask(ME).status_code for _ in range(8)] == [200] * 8
    blocked = ask(ME)
    assert blocked.status_code == 429
    assert blocked.json() == {
        "message": "You are asking too fast. Please wait a few minutes before asking NexusAI again."
    }
    assert int(blocked.headers["retry-after"]) > 0
    assert ask(OTHER).status_code == 200  # another user is not affected
    agent_limiter._hits.clear()


# ── streaming ───────────────────────────────────────────────────────────────────────────
def parse_sse(text):
    events = []
    for block in text.split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if not lines:
            continue
        name = next(line[7:] for line in lines if line.startswith("event: "))
        data = next(line[6:] for line in lines if line.startswith("data: "))
        events.append((name, json.loads(data)))
    return events


def stream(client, body, user=ME):
    with client.stream(
        "POST",
        "/api/agent/ask/stream",
        json=body,
        headers={**headers(user), "Accept-Encoding": "gzip"},
    ) as r:
        return r, "".join(r.iter_text())


def test_streams_progress_then_one_result_event(make_client):
    handler, _ = groq_script(*SEARCH_THEN_ANSWER)
    db = make_db()
    r, text = stream(
        client_for(make_client, handler, db), {"question": "What is happening in Mumbai?"}
    )

    assert r.status_code == 200
    assert r.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert r.headers["cache-control"] == "no-cache, no-transform"
    assert r.headers["x-accel-buffering"] == "no"
    assert "content-encoding" not in r.headers  # compression would hold the stream back
    events = parse_sse(text)
    names = [n for n, _ in events]
    assert names == [
        *("model_start", "model_done", "tool_start", "tool_done"),
        *("model_start", "model_done", "result"),
    ]
    assert events[0][1] == {"type": "model_start", "round": 1, "maxRounds": 5}
    assert events[3][1]["step"]["tool"] == "search_news"
    result = events[-1][1]
    assert result["answer"] == "Trains were delayed." and result["runId"]
    assert db["agentruns"].docs[0]["status"] == "ok"


def test_the_stream_reports_provider_trouble_as_an_error_event(make_client):
    handler, _ = groq_script(httpx2.Response(429, json={}, headers={"retry-after": "120"}))
    client = client_for(make_client, handler, agent_fallback_model="none")
    r, text = stream(client, {"question": "anything new?"})
    assert r.status_code == 200
    assert parse_sse(text)[-1] == (
        "error",
        {
            "status": 429,
            "message": "The AI service is busy right now. Please try again in a minute.",
        },
    )


def test_the_stream_needs_login_and_validates_before_streaming(make_client):
    client = client_for(make_client, groq_script(completion(final_message()))[0])
    assert client.post("/api/agent/ask/stream", json={"question": "hello there"}).status_code == 401
    r = client.post("/api/agent/ask/stream", json={"question": "hi"}, headers=headers())
    assert r.status_code == 400 and r.json()["message"] == "Validation failed"


# ── feedback ────────────────────────────────────────────────────────────────────────────
def run_doc(user=ME, **extra):
    now = datetime.now(UTC).replace(tzinfo=None)
    return {
        "_id": ObjectId(),
        "user": user,
        "question": "q",
        "status": "ok",
        "steps": 1,
        "durationMs": 100,
        "totalTokens": 50,
        "toolsUsed": ["search_news"],
        "createdAt": now,
        **extra,
    }


def test_a_user_can_rate_their_own_run_and_clear_the_rating(make_client):
    run = run_doc()
    client = make_client(db=make_db(agentruns=[run]))

    def rate(rating, user=ME, run_id=run["_id"]):
        return client.patch(
            f"/api/agent/runs/{run_id}/feedback", json={"rating": rating}, headers=headers(user)
        )

    assert rate("up").json() == {"feedback": "up"}
    assert rate("down").json() == {"feedback": "down"}
    assert rate("none").json() == {"feedback": None}


def test_a_user_cannot_rate_someone_elses_run_or_a_missing_one(make_client):
    run = run_doc(user=OTHER)
    client = make_client(db=make_db(agentruns=[run]))
    for run_id in (run["_id"], ObjectId(), "not-an-id"):
        r = client.patch(
            f"/api/agent/runs/{run_id}/feedback", json={"rating": "up"}, headers=headers()
        )
        assert (r.status_code, r.json()) == (404, {"message": "Run not found"})
    assert "feedback" not in run


def test_feedback_validation(make_client):
    client = make_client(db=make_db(agentruns=[run_doc()]))
    r = client.patch(
        f"/api/agent/runs/{ObjectId()}/feedback", json={"rating": "meh"}, headers=headers()
    )
    assert r.status_code == 400


# ── the bookmark Confirm button ─────────────────────────────────────────────────────────
def test_confirming_a_bookmark_saves_once_and_is_idempotent(make_client):
    db = make_db()
    client = make_client(db=db)

    def confirm():
        return client.post(
            "/api/agent/actions/bookmark", json={"articleId": str(ARTICLE)}, headers=headers()
        )

    assert confirm().json() == {"saved": True, "alreadySaved": False}
    assert confirm().json() == {"saved": True, "alreadySaved": True}
    assert db["articles"].docs[0]["savedBy"] == [ME]


def test_bookmark_for_an_unknown_article_and_bad_input(make_client):
    client = make_client(db=make_db())
    r = client.post(
        "/api/agent/actions/bookmark", json={"articleId": str(ObjectId())}, headers=headers()
    )
    assert (r.status_code, r.json()) == (404, {"message": "Article not found"})
    assert (
        client.post(
            "/api/agent/actions/bookmark", json={"articleId": "nope"}, headers=headers()
        ).status_code
        == 400
    )


# ── stats ───────────────────────────────────────────────────────────────────────────────
def stats_db():
    now = datetime.now(UTC).replace(tzinfo=None)
    return make_db(
        agentruns=[
            run_doc(ME, feedback="up", createdAt=now),
            run_doc(ME, status="fallback", steps=3, createdAt=now - timedelta(minutes=1)),
            run_doc(OTHER, createdAt=now),
        ]
    )


def test_my_stats_cover_only_my_runs(make_client):
    r = make_client(db=stats_db()).get("/api/agent/stats", headers=headers())
    body = r.json()
    assert body["totalRuns"] == 2 and body["statusCounts"] == {"ok": 1, "fallback": 1}
    assert body["feedback"]["satisfactionPct"] == 100


def test_stats_for_everyone_are_admin_only(make_client):
    client = make_client(db=stats_db())
    r = client.get("/api/agent/stats/all", headers=headers(ME))
    assert (r.status_code, r.json()) == (403, {"message": "Admin access required"})
    assert client.get("/api/agent/stats/all", headers=headers(ADMIN)).json()["totalRuns"] == 3
    unknown = client.get("/api/agent/stats/all", headers=headers(ObjectId()))
    assert (unknown.status_code, unknown.json()) == (401, {"message": "Not authenticated"})


def test_stats_with_no_runs(make_client):
    body = make_client(db=make_db()).get("/api/agent/stats", headers=headers()).json()
    assert body["totalRuns"] == 0 and body["feedback"]["satisfactionPct"] is None
