"""Request bodies for /api/news."""

from pydantic import BaseModel, Field

from app.schemas.ai import trimmed


class RefreshNewsBody(BaseModel):
    region: trimmed(2, 60) = "mumbai"
    # Express coerced strings like "20" to numbers, so this accepts them too.
    limit: int = Field(12, ge=1, le=50)
