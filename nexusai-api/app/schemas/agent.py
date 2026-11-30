"""Request and reply schemas for /api/agent (the Zod schemas in `schemas/agentSchemas.js`)."""

import re
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field

from app.schemas.ai import trimmed
from app.util import OBJECT_ID_RE


class HistoryMessage(BaseModel):
    # Only user and assistant turns: a client can never smuggle in a "system" instruction.
    role: Literal["user", "assistant"]
    content: trimmed(1, 1500, "String must contain at least 1 character(s)")


class AskAgentBody(BaseModel):
    """Only `question` and `history` are read; anything else in the body (a sneaky `userId`) is
    ignored, so identity can only ever come from the verified login token."""

    question: trimmed(
        5, 500, "Question must be at least 5 characters", "Question must be at most 500 characters"
    )
    history: list[HistoryMessage] = Field(default_factory=list, max_length=6)


def _object_id(value: str) -> str:
    if not OBJECT_ID_RE.match(value):
        raise ValueError("must be a 24-character id")
    return value


ObjectIdStr = Annotated[
    str,
    BeforeValidator(lambda v: v.strip() if isinstance(v, str) else v),
    AfterValidator(_object_id),
]


class FeedbackBody(BaseModel):
    rating: Literal["up", "down", "none"]


class BookmarkBody(BaseModel):
    articleId: ObjectIdStr  # noqa: N815 - the React app sends camelCase


# ── The model's final answer ─────────────────────────────────────────────────────────
# The model is told to reply with this JSON shape, but it is never trusted: the agent loop
# validates it here. Source links must be http(s) so a `javascript:` URL cannot get into the UI.


def _http_url(value: str) -> str:
    value = value.strip() if isinstance(value, str) else value
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError("invalid url")
    parts = urlparse(value)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        raise ValueError("url must start with http:// or https://")
    return value


class SourceLink(BaseModel):
    title: Annotated[str, BeforeValidator(lambda v: v.strip() if isinstance(v, str) else v)] = (
        Field("", max_length=200)
    )
    url: Annotated[str, AfterValidator(_http_url)]


_REF = re.compile(r"^\[?\s*\d{1,3}\s*\]?$")


def _source_ref(value):
    # "2" and "[2]" are accepted as 2.
    if isinstance(value, str) and _REF.match(value):
        return int(re.sub(r"\D", "", value))
    return value


SourceItem = Annotated[
    Annotated[int, Field(ge=1, le=500, strict=True)] | SourceLink, BeforeValidator(_source_ref)
]


def _clean_follow_ups(value):
    # Lenient on purpose: junk here must never invalidate an otherwise good answer.
    if not isinstance(value, list):
        return []
    items = [s.strip()[:120] for s in value if isinstance(s, str) and len(s.strip()) >= 3]
    return items[:3]


class FinalAnswer(BaseModel):
    answer: Annotated[str, BeforeValidator(lambda v: v.strip() if isinstance(v, str) else v)] = (
        Field(min_length=1, max_length=4000)
    )
    sources: list[SourceItem] = Field(default_factory=list, max_length=8)
    followUps: Annotated[list[str], BeforeValidator(_clean_follow_ups)] = Field(  # noqa: N815
        default_factory=list
    )
