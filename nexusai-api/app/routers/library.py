"""/api/library: named reading collections and private notes on articles."""

from fastapi import APIRouter, Depends
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.auth import current_user_id
from app.deps import Db
from app.errors import ApiError
from app.news_view import annotate
from app.schemas.library import CollectionNameBody, NoteBody
from app.util import iso, to_object_id, utcnow

MAX_COLLECTIONS = 20
MAX_ARTICLES = 200
DUPLICATE_NAME = "You already have a collection with that name."

router = APIRouter(prefix="/library", dependencies=[Depends(current_user_id)], tags=["library"])


def shape(c: dict) -> dict:
    articles = c.get("articles") or []
    return {
        "id": str(c["_id"]),
        "name": c["name"],
        "count": len(articles),
        "articleIds": [str(a) for a in articles],
    }


def _collection_id(value: str):
    oid = to_object_id(value)
    if oid is None:
        raise ApiError(400, "Invalid collection id")
    return oid


@router.get("/collections")
async def list_collections(db: Db, user_id: str = Depends(current_user_id)):
    cursor = db["collections"].find({"user": to_object_id(user_id)}).sort("updatedAt", -1)
    return {"collections": [shape(c) for c in await cursor.to_list(None)]}


@router.post("/collections", status_code=201)
async def create_collection(
    body: CollectionNameBody, db: Db, user_id: str = Depends(current_user_id)
):
    user = to_object_id(user_id)
    if await db["collections"].count_documents({"user": user}) >= MAX_COLLECTIONS:
        raise ApiError(400, f"You can have up to {MAX_COLLECTIONS} collections.")
    now = utcnow()
    doc = {
        "user": user,
        "name": body.name,
        "articles": [],
        "createdAt": now,
        "updatedAt": now,
        "__v": 0,
    }
    try:
        doc["_id"] = (await db["collections"].insert_one(doc)).inserted_id
    except DuplicateKeyError as exc:
        raise ApiError(409, DUPLICATE_NAME) from exc
    return {"collection": shape(doc)}


@router.patch("/collections/{collection_id}")
async def rename_collection(
    collection_id: str, body: CollectionNameBody, db: Db, user_id: str = Depends(current_user_id)
):
    oid = _collection_id(collection_id)
    try:
        col = await db["collections"].find_one_and_update(
            {"_id": oid, "user": to_object_id(user_id)},
            {"$set": {"name": body.name, "updatedAt": utcnow()}},
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError as exc:
        raise ApiError(409, DUPLICATE_NAME) from exc
    if not col:
        raise ApiError(404, "Collection not found")
    return {"collection": shape(col)}


@router.delete("/collections/{collection_id}")
async def delete_collection(collection_id: str, db: Db, user_id: str = Depends(current_user_id)):
    oid = _collection_id(collection_id)
    if not await db["collections"].find_one_and_delete({"_id": oid, "user": to_object_id(user_id)}):
        raise ApiError(404, "Collection not found")
    return {"ok": True}


@router.get("/collections/{collection_id}/articles")
async def collection_articles(collection_id: str, db: Db, user_id: str = Depends(current_user_id)):
    oid = _collection_id(collection_id)
    col = await db["collections"].find_one({"_id": oid, "user": to_object_id(user_id)})
    if not col:
        raise ApiError(404, "Collection not found")
    ids = col.get("articles") or []
    found = await db["articles"].find({"_id": {"$in": ids}}).to_list(None)
    by_id = {str(a["_id"]): a for a in found}
    # Newest-added first. An article can be gone (30-day TTL) while the collection still lists it.
    ordered = [by_id[str(i)] for i in reversed(ids) if str(i) in by_id]
    return {"collection": shape(col), "articles": [annotate(a, user_id) for a in ordered]}


@router.post("/collections/{collection_id}/articles/{article_id}")
async def add_to_collection(
    collection_id: str, article_id: str, db: Db, user_id: str = Depends(current_user_id)
):
    col_oid, article_oid = to_object_id(collection_id), to_object_id(article_id)
    if col_oid is None or article_oid is None:
        raise ApiError(400, "Invalid id")
    if not await db["articles"].find_one({"_id": article_oid}, {"_id": 1}):
        raise ApiError(404, "Article not found")
    col = await db["collections"].find_one({"_id": col_oid, "user": to_object_id(user_id)})
    if not col:
        raise ApiError(404, "Collection not found")

    articles = col.get("articles") or []
    if article_oid not in articles:
        if len(articles) >= MAX_ARTICLES:
            raise ApiError(400, f"A collection holds up to {MAX_ARTICLES} articles.")
        await db["collections"].update_one(
            {"_id": col_oid},
            {"$addToSet": {"articles": article_oid}, "$set": {"updatedAt": utcnow()}},
        )
        col["articles"] = [*articles, article_oid]
    return {"collection": shape(col)}


@router.delete("/collections/{collection_id}/articles/{article_id}")
async def remove_from_collection(
    collection_id: str, article_id: str, db: Db, user_id: str = Depends(current_user_id)
):
    col_oid, article_oid = to_object_id(collection_id), to_object_id(article_id)
    if col_oid is None or article_oid is None:
        raise ApiError(400, "Invalid id")
    col = await db["collections"].find_one_and_update(
        {"_id": col_oid, "user": to_object_id(user_id)},
        {"$pull": {"articles": article_oid}, "$set": {"updatedAt": utcnow()}},
        return_document=ReturnDocument.AFTER,
    )
    if not col:
        raise ApiError(404, "Collection not found")
    return {"collection": shape(col)}


@router.get("/notes")
async def list_notes(db: Db, user_id: str = Depends(current_user_id)):
    """A light articleId -> note map, so cards can show a note marker without N requests."""
    cursor = db["notes"].find(
        {"user": to_object_id(user_id)}, {"article": 1, "text": 1, "updatedAt": 1}
    )
    return {
        "notes": [
            {"articleId": str(n["article"]), "text": n["text"], "updatedAt": iso(n["updatedAt"])}
            for n in await cursor.to_list(None)
        ]
    }


@router.put("/notes/{article_id}")
async def save_note(
    article_id: str, body: NoteBody, db: Db, user_id: str = Depends(current_user_id)
):
    oid = to_object_id(article_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    if not await db["articles"].find_one({"_id": oid}, {"_id": 1}):
        raise ApiError(404, "Article not found")
    now = utcnow()
    note = await db["notes"].find_one_and_update(
        {"user": to_object_id(user_id), "article": oid},
        {
            "$set": {"text": body.text, "updatedAt": now},
            "$setOnInsert": {"createdAt": now, "__v": 0},
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return {
        "note": {"articleId": article_id, "text": note["text"], "updatedAt": iso(note["updatedAt"])}
    }


@router.delete("/notes/{article_id}")
async def delete_note(article_id: str, db: Db, user_id: str = Depends(current_user_id)):
    oid = to_object_id(article_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    await db["notes"].delete_one({"user": to_object_id(user_id), "article": oid})
    return {"ok": True}
