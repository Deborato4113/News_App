"""The tools the "Ask NexusAI" agent can call. Each is a thin wrapper around logic the app has,
and each follows the same rules:

1. Inputs from the AI are never trusted: every tool has a Pydantic model and the loop validates the
   arguments BEFORE `run` is called.
2. Identity comes from the logged-in session. `create_tools(user_id=...)` captures the id once. No
   tool schema has a user field, and unknown keys are ignored, so the AI cannot ask for someone
   else's data even if it (or an injected article) tries.
3. Results are small. Everything a tool returns goes back into the model's context window, so
   lists are capped and long text is clipped.
4. Tools that would CHANGE data never do it themselves. `bookmark_article` only proposes the
   action; the user must press Confirm in the UI, which calls a separate authenticated endpoint.

Optional per-tool hooks used by the loop:
  model_view(result): a smaller version of the result to show the AI.
  artifact(result):   something for the UI to render (a quiz card, a confirm button), taken from the
                      tool's own result and never from text the AI wrote.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field

from app.logging import get_logger
from app.schemas.ai import trimmed
from app.services import ai as ai_service
from app.services.groq import GroqClient
from app.util import OBJECT_ID_RE, clip, js_round, to_object_id

log = get_logger("nexusai.agent_tools")

REFRESH_COOLDOWN_SECONDS = 10 * 60  # at most one live refresh per region per 10 minutes
STALE_AFTER_SECONDS = 24 * 60 * 60  # cached news older than this triggers a fresh fetch
LIVE_FETCH_TIMEOUT_SECONDS = 12  # max time search_news waits for a fresh regional fetch

ARTICLE_FIELDS = (
    "title", "summary", "description", "url", "source", "region", "category", "sentiment",
    "publishedAt",
)  # fmt: skip
ARTICLE_PROJECTION = dict.fromkeys(ARTICLE_FIELDS, 1)
TEXT_SCORE = {"$meta": "textScore"}

DATE_NOTE = (
    "Each article has a date. If the user asked for today's or the latest news and the newest "
    "article is older than today, say so and give its date."
)


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    schema: type[BaseModel]
    run: Callable[[Any], Awaitable[dict]]
    summarize: Callable[[dict], str]
    model_view: Callable[[dict], dict] | None = None
    artifact: Callable[[dict], dict | None] | None = None


class ToolSet:
    def __init__(self, tools: list[Tool]):
        self.list = tools
        self._by_name = {t.name: t for t in tools}

    def get(self, name: str) -> Tool | None:
        return self._by_name.get(name)

    def names(self) -> list[str]:
        return [t.name for t in self.list]

    def definitions(self) -> list[dict]:
        """OpenAI/Groq function-calling format."""
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in self.list
        ]


# ── Argument models ─────────────────────────────────────────────────────────────────────
class SearchNewsArgs(BaseModel):
    query: trimmed(2, 100)
    region: trimmed(2, 60) | None = None
    limit: int = Field(4, ge=1, le=8)


def _article_id(value: str) -> str:
    if not OBJECT_ID_RE.match(value):
        raise ValueError("articleId must be a 24-character article id from search_news")
    return value


class GetArticleArgs(BaseModel):
    articleId: Annotated[  # noqa: N815
        str,
        BeforeValidator(lambda v: v.strip() if isinstance(v, str) else v),
        AfterValidator(_article_id),
    ]


class NoArgs(BaseModel):
    pass


class GenerateQuizArgs(BaseModel):
    topic: trimmed(2, 80)
    difficulty: str = Field("medium", pattern="^(easy|medium|hard)$")
    count: int = Field(3, ge=1, le=5)


class CompareRegionsArgs(BaseModel):
    regionA: trimmed(2, 60)  # noqa: N815
    regionB: trimmed(2, 60)  # noqa: N815
    topic: trimmed(2, 100) | None = None
    limit: int = Field(3, ge=1, le=5)


# ── Pure helpers ───────────────────────────────────────────────────────────────────────
def _timestamp(value: datetime) -> float:
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()


def to_article_view(a: dict, summary_max: int = 150) -> dict:
    """Compact on purpose: every field is re-sent to the model on EVERY later round, and free-tier
    AI quotas are counted in tokens per minute."""
    published = a.get("publishedAt")
    return {
        "id": str(a["_id"]),
        "title": clip(a.get("title"), 140),
        "summary": clip(a.get("summary") or a.get("description"), summary_max),
        "source": (a.get("source") or {}).get("name") or "",
        "category": a.get("category"),
        "date": published.date().isoformat() if isinstance(published, datetime) else None,
        "url": a.get("url") or "",
    }


def summarize_attempts(attempts: list[dict]) -> dict:
    """attempts: newest first, each with region, score, total, createdAt."""
    if not attempts:
        return {
            "totalAttempts": 0,
            "message": "This user has not taken any quizzes yet, so there is no history or "
            "weak-topic data.",
        }

    by_topic: dict[str, dict] = {}
    score_sum = total_sum = 0
    for a in attempts:
        t = by_topic.setdefault(
            a["region"], {"topic": a["region"], "attempts": 0, "score": 0, "total": 0}
        )
        t["attempts"] += 1
        t["score"] += a["score"]
        t["total"] += a["total"]
        score_sum += a["score"]
        total_sum += a["total"]

    topics = sorted(
        (
            {
                "topic": t["topic"],
                "attempts": t["attempts"],
                "averagePct": js_round(t["score"] / t["total"] * 100),
            }
            for t in by_topic.values()
        ),
        key=lambda t: t["averagePct"],
    )
    return {
        "totalAttempts": len(attempts),
        "overallPct": js_round(score_sum / total_sum * 100),
        # Lowest-scoring topics first; only topics under 80% count as "weak".
        "weakTopics": [t for t in topics if t["averagePct"] < 80][:3],
        "strongestTopic": topics[-1],
        "recent": [
            {
                "topic": a["region"],
                "score": f"{a['score']}/{a['total']}",
                "date": a["createdAt"].date().isoformat(),
            }
            for a in attempts[:5]
        ],
    }


# ── The tool set ───────────────────────────────────────────────────────────────────────
def create_tools(
    *,
    user_id: str,
    db,
    groq: GroqClient,
    refresh: Callable[[str], Awaitable[None]] | None = None,
    refresh_log: dict[str, float] | None = None,
    clock: Callable[[], float] = time.time,
) -> ToolSet:
    """`refresh(region)` fetches and stores fresh news for a region (the news service). It is
    optional: without it the tools work from the stored articles only."""
    # Fail closed: a tool set with no authenticated user must not exist.
    if not user_id:
        raise ValueError("create_tools requires an authenticated user_id")
    user_oid = to_object_id(user_id)
    if user_oid is None:
        raise ValueError("create_tools requires an authenticated user_id")
    refreshed_at = refresh_log if refresh_log is not None else {}
    articles_col = db["articles"]

    async def search_cached(query: str, region: str | None, limit: int) -> list[dict]:
        flt: dict = {"$text": {"$search": query}}
        if region:
            flt["region"] = region.lower()
        cursor = (
            articles_col.find(flt, {**ARTICLE_PROJECTION, "score": TEXT_SCORE})
            .sort([("score", TEXT_SCORE)])
            .limit(limit)
        )
        return await cursor.to_list(limit)

    async def latest_cached(region: str | None, limit: int) -> list[dict]:
        flt = {"region": region.lower()} if region else {}
        cursor = articles_col.find(flt, ARTICLE_PROJECTION).sort("publishedAt", -1).limit(limit)
        return await cursor.to_list(limit)

    async def lookup(query: str | None, region: str | None, limit: int) -> list[dict]:
        return await (
            search_cached(query, region, limit) if query else latest_cached(region, limit)
        )

    def refresh_allowed(region: str) -> bool:
        # A live fetch costs NewsAPI quota + AI tokens: once a region was refreshed (or tried)
        # recently, do not do it again for every question about it.
        key = region.strip().lower()
        now = clock()
        if now - refreshed_at.get(key, 0) < REFRESH_COOLDOWN_SECONDS:
            return False
        refreshed_at[key] = now  # marked BEFORE fetching so parallel or failed attempts count too
        return True

    async def find_articles(query: str | None, region: str | None, limit: int) -> list[dict]:
        found = await lookup(query, region, limit)
        newest = max(
            (_timestamp(a["publishedAt"]) for a in found if a.get("publishedAt")), default=0
        )
        stale = bool(found) and clock() - newest > STALE_AFTER_SECONDS
        if refresh and region and (not found or stale) and refresh_allowed(region):

            async def live() -> list[dict]:
                try:
                    await refresh(region)
                    return await lookup(query, region, limit)
                except Exception:
                    return []  # best effort: fall through to what we already have

            try:
                fresh = await asyncio.wait_for(live(), LIVE_FETCH_TIMEOUT_SECONDS)
            except TimeoutError:
                fresh = []
            if fresh:
                found = fresh
        return found

    def newest_date(views: list[dict]) -> str | None:
        return max((v["date"] for v in views if v["date"]), default=None)

    # 1. search_news ──────────────────────────────────────────────────────────────────
    async def search_news(args: SearchNewsArgs) -> dict:
        found = await find_articles(args.query, args.region, args.limit)
        if not found:
            return {
                "count": 0,
                "articles": [],
                "note": "No matching articles found in the cache. Do not keep searching: tell the "
                "user nothing was found, or answer from other tools.",
            }
        articles = [to_article_view(a) for a in found]
        return {
            "count": len(found),
            "articles": articles,
            "newestArticleDate": newest_date(articles),
            "note": DATE_NOTE,
        }

    # 2. get_article ──────────────────────────────────────────────────────────────────
    async def get_article(args: GetArticleArgs) -> dict:
        oid = to_object_id(args.articleId)
        a = await articles_col.find_one({"_id": oid}) if oid else None
        if not a:
            return {"error": "No article found with that id."}
        return {
            **to_article_view(a, 240),
            "description": clip(a.get("description"), 1200),
            "biasLevel": a.get("biasLevel"),
            "factCheckNote": clip(a.get("factCheckNote"), 300),
            "note": "Only the description and summary are stored, not the full article body.",
        }

    # 3. get_quiz_history ─────────────────────────────────────────────────────────────
    async def get_quiz_history(_: NoArgs) -> dict:
        # user_oid is the closure value from the session, never from the AI.
        cursor = (
            db["quizattempts"]
            .find({"user": user_oid}, {"region": 1, "score": 1, "total": 1, "createdAt": 1})
            .sort("createdAt", -1)
            .limit(50)
        )
        return summarize_attempts(await cursor.to_list(50))

    # 4. generate_quiz ────────────────────────────────────────────────────────────────
    async def generate_quiz(args: GenerateQuizArgs) -> dict:
        cursor = (
            articles_col.find(
                {"$text": {"$search": args.topic}},
                {"title": 1, "summary": 1, "description": 1, "score": TEXT_SCORE},
            )
            .sort([("score", TEXT_SCORE)])
            .limit(8)
        )
        articles = await cursor.to_list(8)
        if not articles:
            return {"error": f'No recent articles found about "{args.topic}" to build a quiz from.'}
        questions = await ai_service.generate_quiz(
            groq, articles, args.topic, args.count, args.difficulty
        )
        if not questions:
            return {"error": "Quiz generation failed. Try a different topic."}
        return {
            "topic": args.topic,
            "difficulty": args.difficulty,
            "questions": [
                {
                    "question": clip(q["question"], 300),
                    "options": [clip(o, 120) for o in q["options"][:4]],
                    "answer": q["answer"],
                    "explanation": clip(q.get("explanation"), 200),
                }
                for q in questions[: args.count]
            ],
        }

    # 5. compare_regions ──────────────────────────────────────────────────────────────
    async def compare_regions(args: CompareRegionsArgs) -> dict:
        query = args.topic or None
        # Both sides in parallel: a slow live fetch for one must not double the wait.
        a, b = await asyncio.gather(
            find_articles(query, args.regionA, args.limit),
            find_articles(query, args.regionB, args.limit),
        )
        regions = [
            {"region": region, "count": len(lst), "articles": [to_article_view(x) for x in lst]}
            for region, lst in ((args.regionA, a), (args.regionB, b))
        ]
        every = [x for r in regions for x in r["articles"]]
        return {
            "regions": regions,
            **({"newestArticleDate": newest_date(every)} if every else {}),
            "note": DATE_NOTE
            if every
            else "Nothing found for either region. Tell the user; do not keep searching.",
        }

    # 6. daily_briefing ───────────────────────────────────────────────────────────────
    async def daily_briefing(_: NoArgs) -> dict:
        me = await db["users"].find_one({"_id": user_oid}, {"followedRegions": 1})
        followed = list(
            dict.fromkeys(str(r).lower() for r in ((me or {}).get("followedRegions") or []))
        )[:3]

        if not followed:
            articles = [to_article_view(x) for x in await latest_cached(None, 5)]
            return {
                "basedOn": "latest stories overall (the user follows no regions yet)",
                "regions": [{"region": "all", "count": len(articles), "articles": articles}],
                **({"newestArticleDate": newest_date(articles)} if articles else {}),
                "note": DATE_NOTE
                if articles
                else "No articles are stored yet. Tell the user to open a region feed first.",
            }

        lists = await asyncio.gather(*(latest_cached(region, 2) for region in followed))
        regions = [
            {"region": region, "count": len(lst), "articles": [to_article_view(x) for x in lst]}
            for region, lst in zip(followed, lists, strict=True)
        ]
        every = [x for r in regions for x in r["articles"]]
        return {
            "basedOn": "regions the user follows",
            "regions": regions,
            **({"newestArticleDate": newest_date(every)} if every else {}),
            "note": DATE_NOTE
            if every
            else "Nothing stored for the followed regions yet. Tell the user.",
        }

    # 7. bookmark_article (PROPOSES only) ─────────────────────────────────────────────
    async def bookmark_article(args: GetArticleArgs) -> dict:
        oid = to_object_id(args.articleId)
        a = await articles_col.find_one({"_id": oid}) if oid else None
        if not a:
            return {"error": "No article found with that id."}
        if any(str(i) == str(user_oid) for i in a.get("savedBy") or []):
            return {
                "status": "already_saved",
                "title": clip(a.get("title"), 140),
                "message": "This article is already in the user's saved list.",
            }
        return {
            "status": "awaiting_confirmation",
            "articleId": str(a["_id"]),
            "title": clip(a.get("title"), 140),
            "message": "NOTHING has been saved yet. The user now sees a Confirm button. Tell them "
            "to press it to save the article.",
        }

    def obj(properties: dict, required: list[str] | None = None) -> dict:
        return {
            "type": "object",
            "properties": properties,
            **({"required": required} if required else {}),
        }

    tools = [
        Tool(
            "search_news",
            "Search recent news by keyword (id, title, summary, source, date, url; best match first). "
            "Use first for current-events questions. One search is usually enough. If the user names "
            "a place, ALWAYS set region to it: fresh news is fetched when the cache is empty or old.",
            obj(
                {
                    "query": {
                        "type": "string",
                        "description": 'Keywords to search for, e.g. "monsoon flooding"',
                    },
                    "region": {
                        "type": "string",
                        "description": 'Optional region/city, e.g. "mumbai"',
                    },
                    "limit": {
                        "type": "integer",
                        "description": "How many articles to return (1-8, default 4)",
                    },
                },
                ["query"],
            ),
            SearchNewsArgs,
            search_news,
            lambda r: f"{r.get('count', 0)} article(s) found",
        ),
        Tool(
            "get_article",
            "More detail on ONE article by id from search_news: description, bias level, "
            "fact-check note. Not the full web page.",
            obj(
                {
                    "articleId": {
                        "type": "string",
                        "description": "The article id from search_news results",
                    }
                },
                ["articleId"],
            ),
            GetArticleArgs,
            get_article,
            lambda r: f'"{clip(r.get("title"), 60)}"',
        ),
        Tool(
            "get_quiz_history",
            "The CURRENT user's quiz performance: overall score, weakest/strongest topics, recent "
            "attempts. No arguments. Use for progress, weak areas or what to study.",
            obj({}),
            NoArgs,
            get_quiz_history,
            lambda r: (
                f"{r['totalAttempts']} attempt(s), {r['overallPct']}% overall"
                if r.get("totalAttempts")
                else "no quiz history"
            ),
        ),
        Tool(
            "generate_quiz",
            "Make a 1-5 question multiple-choice quiz on a topic from recent news. Use when the user "
            "wants to be quizzed. It appears as an interactive card, so do NOT repeat the questions "
            "or answers; introduce it in one sentence.",
            obj(
                {
                    "topic": {
                        "type": "string",
                        "description": 'Topic or region to quiz on, e.g. "elections" or "mumbai"',
                    },
                    "difficulty": {
                        "type": "string",
                        "enum": ["easy", "medium", "hard"],
                        "description": "Default medium",
                    },
                    "count": {
                        "type": "integer",
                        "description": "Number of questions, 1-5 (default 3)",
                    },
                },
                ["topic"],
            ),
            GenerateQuizArgs,
            generate_quiz,
            lambda r: (
                f'{len(r.get("questions", []))} question(s) on "{r.get("topic")}" ({r.get("difficulty")})'
            ),
            # The AI does not need the questions or answers (the UI shows them), which also saves
            # tokens: it only needs to know the quiz exists.
            model_view=lambda r: {
                "topic": r["topic"],
                "difficulty": r["difficulty"],
                "questionCount": len(r["questions"]),
                "note": "The quiz is now shown to the user as an interactive card. Do not repeat the questions or answers.",
            },
            artifact=lambda r: {
                "kind": "quiz",
                "topic": r["topic"],
                "difficulty": r["difficulty"],
                "questions": r["questions"],
            },
        ),
        Tool(
            "compare_regions",
            "Compare the news in TWO places: top recent articles for each, optional topic keyword. "
            'Use for "compare X and Y" instead of two searches.',
            obj(
                {
                    "regionA": {
                        "type": "string",
                        "description": 'First region/city, e.g. "mumbai"',
                    },
                    "regionB": {
                        "type": "string",
                        "description": 'Second region/city, e.g. "delhi"',
                    },
                    "topic": {
                        "type": "string",
                        "description": 'Optional keyword to focus on, e.g. "flooding"',
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Articles per region (1-5, default 3)",
                    },
                },
                ["regionA", "regionB"],
            ),
            CompareRegionsArgs,
            compare_regions,
            lambda r: (
                f"{sum(x['count'] for x in r['regions'])} article(s) across {len(r['regions'])} regions"
            ),
        ),
        Tool(
            "daily_briefing",
            "The CURRENT user's news briefing: latest stories from regions they follow (or overall). "
            'No arguments. Use for "my briefing", "what did I miss", "catch me up".',
            obj({}),
            NoArgs,
            daily_briefing,
            lambda r: (
                f"{sum(x['count'] for x in r['regions'])} article(s) from {len(r['regions'])} region(s)"
            ),
        ),
        Tool(
            "bookmark_article",
            "Propose saving ONE article (id from search_news) to the user's saved list. Saves nothing "
            "yet: the user sees a Confirm button. Only when asked to save/bookmark. Tell them to "
            "press Confirm.",
            obj({"articleId": {"type": "string", "description": "Article id"}}, ["articleId"]),
            GetArticleArgs,
            bookmark_article,
            lambda r: (
                "already saved"
                if r.get("status") == "already_saved"
                else f'proposed saving "{clip(r.get("title"), 50)}"'
            ),
            artifact=lambda r: (
                {
                    "kind": "action",
                    "action": "bookmark",
                    "articleId": r["articleId"],
                    "title": r["title"],
                }
                if r.get("status") == "awaiting_confirmation"
                else None
            ),
        ),
    ]
    return ToolSet(tools)


__all__ = [
    "OBJECT_ID_RE",
    "Tool",
    "ToolSet",
    "create_tools",
    "summarize_attempts",
    "to_article_view",
]
