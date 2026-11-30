"""/api/news: the feed, search, trending, saved articles, reading history, likes and saves."""

import math
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Request
from pymongo import ReturnDocument

from app.auth import current_user_id
from app.deps import Db, get_groq
from app.errors import ApiError
from app.news_view import annotate
from app.schemas.news import RefreshNewsBody
from app.services.news import refresh_region
from app.util import iso, query_number, to_object_id, utcnow

CACHE_MINUTES = 30
TEXT_SCORE = {"$meta": "textScore"}

router = APIRouter(prefix="/news", dependencies=[Depends(current_user_id)], tags=["news"])


def paging(limit: str | None, page: str | None, default_limit: int) -> tuple[int, int]:
    """(page size 1..50, page number >= 1), reading odd input the way the Express code did."""
    size = int(min(max(query_number(limit, default_limit), 1), 50))
    number = int(max(query_number(page, 1), 1))
    return size, number


def live_refresh(request: Request, db, region: str, limit: int):
    settings = request.app.state.settings
    return refresh_region(
        db=db,
        http=request.app.state.http,
        groq=get_groq(request),
        news_api_key=settings.news_api_key,
        region=region,
        limit=limit,
    )


@router.get("")
async def get_news(
    request: Request,
    db: Db,
    user_id: str = Depends(current_user_id),
    region: str | None = Query(None),
    category: str | None = Query(None),
    limit: str | None = Query(None),
    page: str | None = Query(None),
):
    region = region if region is not None else "mumbai"
    page_size, page_num = paging(limit, page, 12)

    query: dict = {"region": region.lower()}
    if category and category != "All":
        query["category"] = category

    # Anything stored in the last 30 minutes counts as fresh: no new fetch.
    cache_query = {**query, "fetchedAt": {"$gte": utcnow() - timedelta(minutes=CACHE_MINUTES)}}
    articles = db["articles"]
    cached = await (
        articles.find(cache_query)
        .sort("publishedAt", -1)
        .skip((page_num - 1) * page_size)
        .limit(page_size)
        .to_list(page_size)
    )
    total = await articles.count_documents(cache_query)

    if cached:
        return {
            "source": "cache",
            "count": len(cached),
            "total": total,
            "page": page_num,
            "pageSize": page_size,
            "totalPages": math.ceil(total / page_size),
            "articles": [annotate(a, user_id) for a in cached],
        }

    # Nothing fresh: fetch live. Only meaningful for page 1; deeper pages of a region that has
    # not been fetched yet are simply empty until a refresh fills the cache.
    saved = await live_refresh(request, db, region, page_size)
    return {
        "source": "live",
        "count": len(saved),
        "total": len(saved),
        "page": 1,
        "pageSize": page_size,
        "totalPages": 1,
        "articles": [annotate(a, user_id) for a in saved],
    }


@router.post("/refresh")
async def refresh_news(
    body: RefreshNewsBody, request: Request, db: Db, user_id: str = Depends(current_user_id)
):
    saved = await live_refresh(request, db, body.region, body.limit)
    return {
        "source": "live",
        "count": len(saved),
        "articles": [annotate(a, user_id) for a in saved],
    }


# `/search`, `/trending`, `/saved`, `/read-ids` and `/history` are declared BEFORE `/{article_id}`:
# FastAPI matches routes in order, and "search" would otherwise be read as an article id.


@router.get("/search")
async def search_articles(
    db: Db,
    user_id: str = Depends(current_user_id),
    q: str | None = Query(None),
    limit: str | None = Query(None),
    page: str | None = Query(None),
):
    if not q or not q.strip():
        raise ApiError(400, "q (search query) is required")
    page_size, page_num = paging(limit, page, 20)
    flt = {"$text": {"$search": q.strip()}}
    cursor = (
        db["articles"]
        .find(flt, {"score": TEXT_SCORE})
        .sort("score", TEXT_SCORE)
        .skip((page_num - 1) * page_size)
        .limit(page_size)
    )
    results = await cursor.to_list(page_size)
    total = await db["articles"].count_documents(flt)
    return {
        "query": q,
        "total": total,
        "page": page_num,
        "pageSize": page_size,
        "totalPages": math.ceil(total / page_size),
        "articles": [annotate(a, user_id) for a in results],
    }


@router.get("/trending")
async def get_trending(db: Db, region: str | None = Query(None), hours: str | None = Query(None)):
    hours_n = query_number(hours, 24) if hours is not None else 24
    since = utcnow() - timedelta(hours=hours_n)
    match: dict = {"fetchedAt": {"$gte": since}}
    if region:
        match["region"] = region.lower()

    def grouped(field: str) -> list[dict]:
        return [{"$match": match}, {"$group": {"_id": f"${field}", "count": {"$sum": 1}}}]

    articles = db["articles"]
    by_category = await (
        await articles.aggregate([*grouped("category"), {"$sort": {"count": -1}}])
    ).to_list(None)
    by_sentiment = await (await articles.aggregate(grouped("sentiment"))).to_list(None)
    total = await articles.count_documents(match)
    return {
        "region": region or "all",
        "hours": int(hours_n) if hours_n == int(hours_n) else hours_n,
        "total": total,
        "byCategory": [{"category": c["_id"], "count": c["count"]} for c in by_category],
        "bySentiment": [{"sentiment": s["_id"], "count": s["count"]} for s in by_sentiment],
    }


@router.get("/saved")
async def get_saved_articles(
    db: Db,
    user_id: str = Depends(current_user_id),
    page: str | None = Query(None),
    limit: str | None = Query(None),
):
    page_size, page_num = paging(limit, page, 20)
    flt = {"savedBy": to_object_id(user_id)}
    articles = (
        await db["articles"]
        .find(flt)
        .sort("fetchedAt", -1)
        .skip((page_num - 1) * page_size)
        .limit(page_size)
        .to_list(page_size)
    )
    total = await db["articles"].count_documents(flt)
    return {
        "total": total,
        "page": page_num,
        "pageSize": page_size,
        "totalPages": math.ceil(total / page_size),
        "articles": [annotate(a, user_id) for a in articles],
    }


@router.get("/read-ids")
async def get_read_ids(db: Db, user_id: str = Depends(current_user_id)):
    """Ids of recently read articles, so cards can be dimmed without a flag on every article."""
    rows = (
        await db["readings"]
        .find({"user": to_object_id(user_id)}, {"article": 1})
        .sort("readAt", -1)
        .limit(500)
        .to_list(500)
    )
    return {"ids": [str(r["article"]) for r in rows]}


@router.get("/history")
async def get_history(
    db: Db,
    user_id: str = Depends(current_user_id),
    page: str | None = Query(None),
    limit: str | None = Query(None),
):
    page_size, page_num = paging(limit, page, 20)
    flt = {"user": to_object_id(user_id)}
    rows = (
        await db["readings"]
        .find(flt)
        .sort("readAt", -1)
        .skip((page_num - 1) * page_size)
        .limit(page_size)
        .to_list(page_size)
    )
    total = await db["readings"].count_documents(flt)
    found = await db["articles"].find({"_id": {"$in": [r["article"] for r in rows]}}).to_list(None)
    by_id = {a["_id"]: a for a in found}
    return {
        "total": total,
        "page": page_num,
        "pageSize": page_size,
        "totalPages": math.ceil(total / page_size),
        # An article can be pruned (30-day expiry) while its reading row lives on.
        "articles": [
            {**annotate(by_id[r["article"]], user_id), "readAt": iso(r["readAt"])}
            for r in rows
            if r["article"] in by_id
        ],
    }


async def _toggle(db, article_id: str, user_id: str, field: str) -> tuple[bool, int]:
    """Add the user to `likedBy`/`savedBy` if absent, remove them if present."""
    oid, user = to_object_id(article_id), to_object_id(user_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    article = await db["articles"].find_one({"_id": oid}, {field: 1})
    if not article:
        raise ApiError(404, "Article not found")
    already = user in (article.get(field) or [])
    # One atomic update, so two quick taps cannot overwrite each other's change.
    updated = await db["articles"].find_one_and_update(
        {"_id": oid},
        {("$pull" if already else "$addToSet"): {field: user}},
        return_document=ReturnDocument.AFTER,
    )
    return not already, len((updated or {}).get(field) or [])


@router.post("/{article_id}/like")
async def toggle_like(article_id: str, db: Db, user_id: str = Depends(current_user_id)):
    liked, count = await _toggle(db, article_id, user_id, "likedBy")
    return {"liked": liked, "likeCount": count}


@router.post("/{article_id}/save")
async def toggle_save(article_id: str, db: Db, user_id: str = Depends(current_user_id)):
    saved, count = await _toggle(db, article_id, user_id, "savedBy")
    return {"saved": saved, "saveCount": count}


@router.post("/{article_id}/read")
async def mark_read(article_id: str, db: Db, user_id: str = Depends(current_user_id)):
    """Idempotent: opening an article again just refreshes the timestamp."""
    oid = to_object_id(article_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    if not await db["articles"].find_one({"_id": oid}, {"_id": 1}):
        raise ApiError(404, "Article not found")
    await db["readings"].update_one(
        {"user": to_object_id(user_id), "article": oid},
        {"$set": {"readAt": utcnow()}},
        upsert=True,
    )
    return {"ok": True}


@router.get("/{article_id}")
async def get_article(article_id: str, db: Db, user_id: str = Depends(current_user_id)):
    oid = to_object_id(article_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    article = await db["articles"].find_one({"_id": oid})
    if not article:
        raise ApiError(404, "Article not found")
    return annotate(article, user_id)
