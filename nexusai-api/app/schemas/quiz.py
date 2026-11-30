"""Request body for POST /api/quiz/attempts."""

from pydantic import BaseModel, Field, ValidationInfo, field_validator

from app.schemas.ai import trimmed


class RecordAttemptBody(BaseModel):
    region: trimmed(2, 60)
    # `total` is declared first so `score` can be compared with it while validating.
    total: int = Field(ge=1)
    score: int = Field(ge=0)

    @field_validator("score")
    @classmethod
    def _score_within_total(cls, score: int, info: ValidationInfo) -> int:
        total = info.data.get("total")
        if total is not None and score > total:
            raise ValueError("score cannot be greater than total")
        return score
