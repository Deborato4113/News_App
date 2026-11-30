"""Request bodies for /api/library, /api/news comments and /api/admin."""

from pydantic import BaseModel, Field

from app.schemas.ai import trimmed


class CollectionNameBody(BaseModel):
    name: trimmed(1, 40, "Give the collection a name")


class NoteBody(BaseModel):
    text: trimmed(1, 500, "Write something first", "Notes are limited to 500 characters")


class AddCommentBody(BaseModel):
    text: trimmed(1, 500, "Comment cannot be empty")


class FlagArticleBody(BaseModel):
    reason: trimmed(3, 300, "Give a short reason")


class BulkRefreshBody(BaseModel):
    regions: list[trimmed(2, 60)] = Field(min_length=1, max_length=20)
    limit: int = Field(12, ge=1, le=50)
