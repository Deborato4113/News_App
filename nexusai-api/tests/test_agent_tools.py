"""The agent's tools against a fake database (the real tool code, no MongoDB)."""

from datetime import UTC, datetime, timedelta

import pytest
from bson import ObjectId

from app.services import agent_tools
from app.services.agent_tools import create_tools, summarize_attempts, to_article_view
from tests.conftest import FakeDb

pytestmark = pytest.mark.anyio

ME = ObjectId()
OTHER = ObjectId()
A1, A2, A3 = ObjectId(), ObjectId(), ObjectId()
NOW = datetime.now(UTC).replace(tzinfo=None)


def article(_id, title, region="mumbai", days_ago=0, **extra):
    return {
        "_id": _id,
        "title": title,
        "summary": f"Summary of {title}",
        "description": f"Long description of {title}",
        "url": f"https://example.com/{_id}",
        "source": {"name": "Example News"},
        "region": region,
        "category": "General",
        "publishedAt": NOW - timedelta(days=days_ago),
        **extra,
    }


def make_db(**extra):
    return FakeDb(
        articles=[
            article(
                A1,
                "Mumbai floods disrupt trains",
                days_ago=0,
                biasLevel="low",
                factCheckNote="Check dates",
            ),
            article(A2, "Mumbai metro opens new line", days_ago=1),
            article(A3, "Delhi smog worsens", region="delhi", days_ago=2, savedBy=[ME]),
        ],
        **extra,
    )


def tools_for(db=None, **kw):
    return create_tools(user_id=str(ME), db=db or make_db(), groq=object(), **kw)


async def call(tools, name, args=None):
    tool = tools.get(name)
    return await tool.run(tool.schema.model_validate(args or {}))


# ── safety ──────────────────────────────────────────────────────────────────────────────
def test_refuses_to_exist_without_an_authenticated_user_id():
    for bad in ("", None, "not-an-object-id"):
        with pytest.raises(ValueError):
            create_tools(user_id=bad, db=make_db(), groq=object())


def test_every_tool_is_listed_in_function_calling_format_and_none_take_a_user_id():
    tools = tools_for()
    assert tools.names() == [
        "search_news", "get_article", "get_quiz_history", "generate_quiz",
        "compare_regions", "daily_briefing", "bookmark_article",
    ]  # fmt: skip
    for definition in tools.definitions():
        assert definition["type"] == "function"
        props = definition["function"]["parameters"].get("properties", {})
        assert not {"user", "userId", "user_id"} & set(props)


def test_an_attacker_supplied_user_id_is_stripped_from_tool_arguments():
    tool = tools_for().get("search_news")
    parsed = tool.schema.model_validate({"query": "floods", "userId": "someone-else"})
    assert not hasattr(parsed, "userId")


def test_argument_limits():
    tool = tools_for().get("search_news")
    assert tool.schema.model_validate({"query": "x" * 5}).limit == 4
    for bad in ({"query": "a"}, {"query": "ok", "limit": 9}, {"query": "ok", "limit": 0}):
        with pytest.raises(Exception, match="validation error"):
            tool.schema.model_validate(bad)
    with pytest.raises(Exception, match="articleId must be a 24-character"):
        tools_for().get("get_article").schema.model_validate({"articleId": "short"})


# ── search_news ─────────────────────────────────────────────────────────────────────────
async def test_search_returns_compact_article_views_best_match_first():
    result = await call(tools_for(), "search_news", {"query": "mumbai floods"})
    assert result["count"] == 2
    first = result["articles"][0]
    assert first == {
        "id": str(A1),
        "title": "Mumbai floods disrupt trains",
        "summary": "Summary of Mumbai floods disrupt trains",
        "source": "Example News",
        "category": "General",
        "date": NOW.date().isoformat(),
        "url": f"https://example.com/{A1}",
    }
    assert result["newestArticleDate"] == NOW.date().isoformat()
    assert "older than today" in result["note"]


async def test_search_filters_by_lowercased_region():
    db = make_db()
    result = await call(tools_for(db), "search_news", {"query": "smog", "region": "Delhi"})
    assert [a["title"] for a in result["articles"]] == ["Delhi smog worsens"]
    assert db["articles"].last_filter == {"$text": {"$search": "smog"}, "region": "delhi"}


async def test_search_with_no_matches_says_so_and_discourages_repeating():
    result = await call(tools_for(), "search_news", {"query": "volcano"})
    assert result["count"] == 0 and result["articles"] == []
    assert "Do not keep searching" in result["note"]


async def test_search_respects_the_limit():
    result = await call(tools_for(), "search_news", {"query": "mumbai", "limit": 1})
    assert result["count"] == 1


def test_article_views_clip_long_text_and_handle_missing_fields():
    long = {"_id": A1, "title": "T" * 300, "summary": "S" * 400}
    view = to_article_view(long)
    assert len(view["title"]) == 140 and view["title"].endswith("…")
    assert len(view["summary"]) == 150
    assert view["source"] == "" and view["date"] is None and view["url"] == ""


# ── live refresh ────────────────────────────────────────────────────────────────────────
async def test_a_stale_region_triggers_one_refresh_then_a_cooldown():
    db = FakeDb(articles=[article(A1, "Old Pune story", region="pune", days_ago=3)])
    refreshed = []

    async def refresh(region):
        refreshed.append(region)
        db["articles"].docs.append(article(A2, "Fresh Pune story", region="pune"))

    log: dict = {}
    tools = create_tools(user_id=str(ME), db=db, groq=object(), refresh=refresh, refresh_log=log)
    first = await call(tools, "search_news", {"query": "pune", "region": "Pune"})
    assert refreshed == ["Pune"]
    assert "Fresh Pune story" in [a["title"] for a in first["articles"]]
    await call(tools, "search_news", {"query": "story", "region": "pune"})
    assert refreshed == ["Pune"]  # cooldown: not again within 10 minutes


async def test_an_empty_region_triggers_a_refresh_and_a_failing_refresh_is_harmless():
    db = FakeDb(articles=[])

    async def refresh(region):
        raise RuntimeError("newsapi down")

    tools = create_tools(user_id=str(ME), db=db, groq=object(), refresh=refresh)
    result = await call(tools, "search_news", {"query": "anything", "region": "goa"})
    assert result["count"] == 0


async def test_a_slow_refresh_is_abandoned(monkeypatch):
    import asyncio

    monkeypatch.setattr(agent_tools, "LIVE_FETCH_TIMEOUT_SECONDS", 0.05)

    async def refresh(region):
        await asyncio.sleep(5)

    tools = create_tools(user_id=str(ME), db=FakeDb(articles=[]), groq=object(), refresh=refresh)
    assert (await call(tools, "search_news", {"query": "x1", "region": "goa"}))["count"] == 0


async def test_without_a_refresh_function_the_stored_articles_are_used():
    db = FakeDb(articles=[article(A1, "Old Pune story", region="pune", days_ago=5)])
    result = await call(tools_for(db), "search_news", {"query": "pune", "region": "pune"})
    assert result["count"] == 1


# ── get_article ─────────────────────────────────────────────────────────────────────────
async def test_get_article_adds_description_bias_and_fact_check_note():
    result = await call(tools_for(), "get_article", {"articleId": str(A1)})
    assert result["biasLevel"] == "low" and result["factCheckNote"] == "Check dates"
    assert result["description"].startswith("Long description")
    assert "not the full article body" in result["note"]


async def test_get_article_unknown_id():
    result = await call(tools_for(), "get_article", {"articleId": "f" * 24})
    assert result == {"error": "No article found with that id."}


# ── quiz history ────────────────────────────────────────────────────────────────────────
def attempts_db():
    def attempt(user, region, score, total, days_ago):
        return {"user": user, "region": region, "score": score, "total": total,
                "createdAt": NOW - timedelta(days=days_ago)}  # fmt: skip

    return make_db(
        quizattempts=[
            attempt(ME, "mumbai", 2, 5, 0),
            attempt(ME, "delhi", 5, 5, 1),
            attempt(OTHER, "pune", 0, 5, 0),
        ]
    )


async def test_quiz_history_reads_only_the_current_users_attempts():
    result = await call(tools_for(attempts_db()), "get_quiz_history")
    assert result["totalAttempts"] == 2
    assert result["overallPct"] == 70
    assert result["weakTopics"] == [{"topic": "mumbai", "attempts": 1, "averagePct": 40}]
    assert result["strongestTopic"]["topic"] == "delhi"
    assert result["recent"][0] == {
        "topic": "mumbai",
        "score": "2/5",
        "date": NOW.date().isoformat(),
    }
    assert "pune" not in str(result)


async def test_quiz_history_with_no_attempts():
    result = await call(tools_for(), "get_quiz_history")
    assert result["totalAttempts"] == 0 and "not taken any quizzes" in result["message"]


def test_summarize_attempts_treats_only_topics_under_80_percent_as_weak():
    day = datetime(2026, 11, 1)
    rows = [
        {"region": "a", "score": 4, "total": 5, "createdAt": day},
        {"region": "b", "score": 3, "total": 5, "createdAt": day},
        {"region": "c", "score": 1, "total": 5, "createdAt": day},
        {"region": "d", "score": 2, "total": 5, "createdAt": day},
        {"region": "e", "score": 0, "total": 5, "createdAt": day},
    ]
    summary = summarize_attempts(rows)
    assert [t["topic"] for t in summary["weakTopics"]] == ["e", "c", "d"]
    assert summary["strongestTopic"]["topic"] == "a"
    assert len(summary["recent"]) == 5


# ── generate_quiz ───────────────────────────────────────────────────────────────────────
QUESTION = {
    "question": "Q?",
    "options": ["A) 1", "B) 2", "C) 3", "D) 4"],
    "answer": "B",
    "explanation": "Because.",
}


async def test_generate_quiz_builds_questions_from_matching_articles(monkeypatch):
    seen = {}

    async def fake_generate(groq, articles, topic, count, difficulty):
        seen.update(
            topic=topic, count=count, difficulty=difficulty, titles=[a["title"] for a in articles]
        )
        return [QUESTION] * 5

    monkeypatch.setattr(agent_tools.ai_service, "generate_quiz", fake_generate)
    tools = tools_for()
    result = await call(
        tools, "generate_quiz", {"topic": "mumbai", "difficulty": "hard", "count": 2}
    )

    assert seen["difficulty"] == "hard" and seen["count"] == 2
    assert "Mumbai floods disrupt trains" in seen["titles"]
    assert len(result["questions"]) == 2  # capped to what was asked
    tool = tools.get("generate_quiz")
    view = tool.model_view(result)
    assert view["questionCount"] == 2 and "questions" not in view  # no questions or answers
    assert "Do not repeat the questions" in view["note"]
    assert tool.artifact(result)["kind"] == "quiz"


async def test_generate_quiz_with_no_articles_or_no_questions(monkeypatch):
    result = await call(tools_for(), "generate_quiz", {"topic": "volcano"})
    assert "No recent articles found about" in result["error"]

    async def nothing(*a, **k):
        return []

    monkeypatch.setattr(agent_tools.ai_service, "generate_quiz", nothing)
    assert (await call(tools_for(), "generate_quiz", {"topic": "mumbai"}))["error"].startswith(
        "Quiz generation failed"
    )


# ── compare_regions / daily_briefing ────────────────────────────────────────────────────
async def test_compare_regions_returns_both_sides():
    result = await call(tools_for(), "compare_regions", {"regionA": "Mumbai", "regionB": "delhi"})
    assert [(r["region"], r["count"]) for r in result["regions"]] == [("Mumbai", 2), ("delhi", 1)]
    assert "newestArticleDate" in result


async def test_compare_regions_with_nothing_found():
    result = await call(tools_for(), "compare_regions", {"regionA": "x1", "regionB": "y1"})
    assert "newestArticleDate" not in result and "Nothing found" in result["note"]


async def test_daily_briefing_uses_the_regions_the_user_follows():
    db = make_db(users=[{"_id": ME, "followedRegions": ["Mumbai", "mumbai", "Delhi"]}])
    result = await call(tools_for(db), "daily_briefing")
    assert result["basedOn"] == "regions the user follows"
    assert [r["region"] for r in result["regions"]] == ["mumbai", "delhi"]
    assert result["regions"][0]["count"] == 2


async def test_daily_briefing_without_followed_regions_shows_the_latest_overall():
    result = await call(tools_for(make_db(users=[{"_id": ME}])), "daily_briefing")
    assert "follows no regions" in result["basedOn"]
    assert result["regions"][0]["region"] == "all" and result["regions"][0]["count"] == 3


async def test_daily_briefing_with_nothing_stored():
    result = await call(tools_for(FakeDb()), "daily_briefing")
    assert "No articles are stored yet" in result["note"]


# ── bookmark_article ────────────────────────────────────────────────────────────────────
async def test_bookmark_only_proposes_and_saves_nothing():
    db = make_db()
    tools = tools_for(db)
    result = await call(tools, "bookmark_article", {"articleId": str(A1)})
    assert (
        result["status"] == "awaiting_confirmation"
        and "NOTHING has been saved" in result["message"]
    )
    assert "savedBy" not in db["articles"].docs[0]
    assert tools.get("bookmark_article").artifact(result) == {
        "kind": "action", "action": "bookmark", "articleId": str(A1), "title": result["title"],
    }  # fmt: skip


async def test_bookmark_of_an_already_saved_article_shows_no_confirm_button():
    tools = tools_for()
    result = await call(tools, "bookmark_article", {"articleId": str(A3)})
    assert result["status"] == "already_saved"
    assert tools.get("bookmark_article").artifact(result) is None


async def test_bookmark_of_an_unknown_article():
    result = await call(tools_for(), "bookmark_article", {"articleId": "f" * 24})
    assert "error" in result
