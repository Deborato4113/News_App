"""Article comments. Mounted under /api/news, like the Express routes."""

from fastapi import APIRouter, Depends

from app.auth import current_user_id
from app.deps import Db
from app.errors import ApiError
from app.schemas.library import AddCommentBody
from app.util import serialize, to_object_id, utcnow

# Registered BEFORE the news router so `/news/comments/{id}` is not read as an article id.
router = APIRouter(prefix="/news", dependencies=[Depends(current_user_id)], tags=["comments"])


@router.get("/{article_id}/comments")
async def get_comments(article_id: str, db: Db):
    oid = to_object_id(article_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    comments = await db["comments"].find({"article": oid}).sort("createdAt", -1).to_list(None)
    users = (
        await db["users"]
        .find({"_id": {"$in": list({c["user"] for c in comments})}}, {"name": 1})
        .to_list(None)
    )
    names = {u["_id"]: u.get("name") for u in users}
    return {
        "count": len(comments),
        "comments": [
            {
                "id": str(c["_id"]),
                "text": c["text"],
                "createdAt": serialize(c["createdAt"]),
                # A deleted account still shows its old comments, under a placeholder name.
                "user": {"id": str(c["user"]), "name": names[c["user"]]}
                if c["user"] in names
                else {"name": "Deleted user"},
            }
            for c in comments
        ],
    }


@router.post("/{article_id}/comments", status_code=201)
async def add_comment(
    article_id: str, body: AddCommentBody, db: Db, user_id: str = Depends(current_user_id)
):
    oid = to_object_id(article_id)
    if oid is None:
        raise ApiError(400, "Invalid article id")
    if not await db["articles"].find_one({"_id": oid}, {"_id": 1}):
        raise ApiError(404, "Article not found")
    user_oid = to_object_id(user_id)
    user = await db["users"].find_one({"_id": user_oid}, {"name": 1})
    if not user:
        raise ApiError(404, "User not found")
    now = utcnow()
    comment = {
        "article": oid,
        "user": user_oid,
        "text": body.text,
        "createdAt": now,
        "updatedAt": now,
        "__v": 0,
    }
    comment["_id"] = (await db["comments"].insert_one(comment)).inserted_id
    return {
        "id": str(comment["_id"]),
        "text": comment["text"],
        "createdAt": serialize(now),
        "user": {"id": str(user["_id"]), "name": user["name"]},
    }


@router.delete("/comments/{comment_id}")
async def delete_comment(comment_id: str, db: Db, user_id: str = Depends(current_user_id)):
    """A user can delete their own comment; an admin can delete any comment."""
    oid = to_object_id(comment_id)
    if oid is None:
        raise ApiError(400, "Invalid comment id")
    comment = await db["comments"].find_one({"_id": oid})
    if not comment:
        raise ApiError(404, "Comment not found")
    if str(comment["user"]) != user_id:
        me = await db["users"].find_one({"_id": to_object_id(user_id)}, {"role": 1})
        if not me or me.get("role") != "admin":
            raise ApiError(403, "Not allowed to delete this comment")
    await db["comments"].delete_one({"_id": oid})
    return {"message": "Comment deleted"}
