"""How an article document is shaped for the API."""

from app.util import serialize


def annotate(doc: dict, user_id: str | None) -> dict:
    """Replace the raw likedBy/savedBy id lists (which would show every liker's user id to every
    client) with a count plus "did THIS user like/save it" flags, so the heart and bookmark
    buttons start in the right state on page load."""
    liked_by = [str(i) for i in doc.get("likedBy") or []]
    saved_by = [str(i) for i in doc.get("savedBy") or []]
    out = {k: v for k, v in doc.items() if k not in ("likedBy", "savedBy")}
    out.update(
        likeCount=len(liked_by),
        saveCount=len(saved_by),
        likedByMe=bool(user_id) and user_id in liked_by,
        savedByMe=bool(user_id) and user_id in saved_by,
    )
    return serialize(out)
