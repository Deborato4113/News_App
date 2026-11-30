"""/api/admin: dashboard numbers and article moderation. Admins only."""

import math
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Request
from pymongo import ReturnDocument

from app.auth import current_user_id, require_admin
from app.deps import Db
from app.errors import ApiError
from app.logging import get_logger
from app.routers.news import live_refresh
from app.schemas.library import BulkRefreshBody, FlagArticleBody
from app.util import query_number, serialize, to_object_id, utcnow

log = get_logger("nexusai.admin")

# Every route here needs a logged-in user whose role is "admin" in the database.
router = APIRouter(
    prefix="/admin",
    dependencies=[Depends(current_user_id), Depends(require_admin)],
    tags=["admin"],
)


def _count_by(field: str, limit: int | None = None) -> list[dict]:
    pipeline: list[dict] = [
        {"$group": {"_id": f"${field}", "count": {"$sum": 1}}},
        {"$sort": {"count": -1}},
    ]
    if limit:
        pipeline.append({"$limit": limit})
    return pipeline


@router.get("/stats")
async def get_stats(db: Db):
    day_ago = utcnow() - timedelta(days=1)
    articles = db["articles"]
    by_region = await (await articles.aggregate(_count_by("region", 10))).to_list(None)
    by_category = await (await articles.aggregate(_count_by("category"))).to_list(None)
    return {
        "totalUsers": await db["users"].count_documents({}),
        "totalArticles": await articles.count_documents({}),
        "articlesLast24h": await articles.count_documents({"fetchedAt": {"$gte": day_ago}}),
        "flaggedCount": await articles.count_documents({"flagged": True}),
        "totalComments": await db["comments"].count_documents({}),
        "byRegion": [{"region": r["_id"], "count": r["count"]} for r in by_region],
        "byCategory": [{"category": c["_id"], "count": c["count"]} for c in by_category],
    }


@router.get("/articles")
async def list_articles(
    db: Db,
    flagged: str | None = Query(None),
    region: str | None = Query(None),
    page: str | None = Query(None),
    limit: str | None = Query(None),
):
    page_size = int(min(max(query_number(limit, 20), 1), 100))
    page_num = int(max(query_number(page, 1), 1))
    query: dict = {}
    if flagged == "true":
        query["flagged"] = True
    if region:
        query["region"] = region.lower()
    cursor = (
        db["articles"]
        .find(query)
        .sort("fetchedAt", -1)
        .skip((page_num - 1) * page_size)
        .limit(page_size)
    )
    total = await db["articles"].count_documents(query)
    return {
        "articles": serialize(await cursor.to_list(page_size)),
        "total": total,
        "page": page_num,
        "pageSize": page_size,
        "totalPages": math.ceil(total / page_size),
    }


async def _set_flag(db, article_id: str, fields: dict) -> dict:
    oid = to_object_id(article_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    article = await db["articles"].find_one_and_update(
        {"_id": oid},
        {"$set": {**fields, "updatedAt": utcnow()}},
        return_document=ReturnDocument.AFTER,
    )
    if not article:
        raise ApiError(404, "Article not found")
    return article


@router.post("/articles/{article_id}/flag")
async def flag_article(
    article_id: str, body: FlagArticleBody, db: Db, admin_id: str = Depends(current_user_id)
):
    article = await _set_flag(db, article_id, {"flagged": True, "flagReason": body.reason})
    log.info("article_flagged", article_id=article_id, admin_id=admin_id, reason=body.reason)
    return serialize(article)


@router.post("/articles/{article_id}/unflag")
async def unflag_article(article_id: str, db: Db):
    return serialize(await _set_flag(db, article_id, {"flagged": False, "flagReason": ""}))


@router.delete("/articles/{article_id}")
async def delete_article(article_id: str, db: Db, admin_id: str = Depends(current_user_id)):
    oid = to_object_id(article_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    if not await db["articles"].find_one_and_delete({"_id": oid}):
        raise ApiError(404, "Article not found")
    await db["comments"].delete_many({"article": oid})
    log.info("article_deleted_by_admin", article_id=article_id, admin_id=admin_id)
    return {"message": "Article deleted"}


@router.post("/refresh")
async def bulk_refresh(body: BulkRefreshBody, request: Request, db: Db):
    """Pre-warm the cache for several regions. One after another, not in parallel, to stay well
    under the news provider's rate limits."""
    results = []
    for region in body.regions:
        try:
            saved = await live_refresh(request, db, region, body.limit)
            results.append({"region": region, "count": len(saved), "ok": True})
        except Exception as exc:
            message = exc.message if isinstance(exc, ApiError) else str(exc)
            results.append({"region": region, "ok": False, "error": message})
    return {"results": results}
