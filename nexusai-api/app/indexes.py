"""MongoDB indexes this API depends on.

Mongoose created these automatically in the Express backend. They are declared here with the same
keys and options (so the same index names), which makes creating them a no-op against a database
Express already set up, and gives a fresh database what it needs, including the TTL indexes that
delete old records.
"""

from pymongo import ASCENDING, DESCENDING

from app.logging import get_logger

log = get_logger("nexusai.indexes")

DAY = 24 * 60 * 60

# collection -> [(keys, options)]
INDEXES: dict[str, list[tuple[list[tuple[str, int | str]], dict]]] = {
    "users": [
        ([("email", ASCENDING)], {"unique": True}),
        # `sparse`: only Google accounts have a googleId, and many users may have none.
        ([("googleId", ASCENDING)], {"unique": True, "sparse": True}),
    ],
    "articles": [
        ([("title", ASCENDING), ("region", ASCENDING)], {"unique": True}),
        ([("region", ASCENDING), ("fetchedAt", DESCENDING)], {}),
        # The feed query: one region, optionally one category, newest first.
        ([("region", ASCENDING), ("category", ASCENDING), ("publishedAt", DESCENDING)], {}),
        ([("flagged", ASCENDING), ("fetchedAt", DESCENDING)], {}),  # the admin "flagged" view
        ([("savedBy", ASCENDING)], {}),  # "my saved articles"
        (
            # Full-text search, weighted so a title match outranks a description match.
            [("title", "text"), ("summary", "text"), ("description", "text")],
            {"weights": {"title": 5, "summary": 3, "description": 1}, "name": "ArticleTextIndex"},
        ),
        # Articles older than 30 days are dropped by MongoDB itself.
        ([("fetchedAt", ASCENDING)], {"expireAfterSeconds": 30 * DAY}),
    ],
    "comments": [([("article", ASCENDING), ("createdAt", DESCENDING)], {})],
    "collections": [
        ([("user", ASCENDING), ("updatedAt", DESCENDING)], {}),
        ([("user", ASCENDING), ("name", ASCENDING)], {"unique": True}),
    ],
    "notes": [([("user", ASCENDING), ("article", ASCENDING)], {"unique": True})],
    "readings": [
        ([("user", ASCENDING), ("article", ASCENDING)], {"unique": True}),
        ([("user", ASCENDING), ("readAt", DESCENDING)], {}),
        ([("readAt", ASCENDING)], {"expireAfterSeconds": 90 * DAY}),  # history is a convenience
    ],
    "agentruns": [
        ([("user", ASCENDING), ("createdAt", DESCENDING)], {}),
        ([("createdAt", DESCENDING)], {}),
        # Analytics do not need to live forever: drop runs after 90 days.
        ([("createdAt", ASCENDING)], {"expireAfterSeconds": 90 * DAY}),
    ],
    "quizattempts": [
        ([("user", ASCENDING), ("createdAt", DESCENDING)], {}),
    ],
}


async def ensure_indexes(db) -> None:
    """Create any missing index. A failure is logged and skipped: the API still serves requests."""
    for collection, indexes in INDEXES.items():
        for keys, options in indexes:
            try:
                await db[collection].create_index(keys, **options)
            except Exception as exc:
                log.error(
                    "index_not_created", collection=collection, keys=keys, error=type(exc).__name__
                )
