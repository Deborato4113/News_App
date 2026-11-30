"""Small helpers shared by several modules."""

import math
import re
from datetime import UTC, datetime

from bson import ObjectId
from bson.errors import InvalidId

OBJECT_ID_RE = re.compile(r"^[a-f\d]{24}$", re.IGNORECASE)


def js_round(value: float) -> int:
    """Round half up, like JavaScript's Math.round (Python's round() rounds half to even)."""
    return math.floor(value + 0.5)


def clip(text, max_len: int) -> str:
    """Collapse whitespace and cut to `max_len` characters, ending in an ellipsis if cut."""
    s = re.sub(r"\s+", " ", "" if text is None else str(text)).strip()
    return f"{s[: max_len - 1]}…" if len(s) > max_len else s


def to_object_id(value: str) -> ObjectId | None:
    try:
        return ObjectId(value) if OBJECT_ID_RE.match(value or "") else None
    except InvalidId:
        return None


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime) -> str:
    """ISO 8601 with milliseconds and a Z, the way JSON.stringify writes a Date."""
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    return value.replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"


def serialize(value):
    """Turn a MongoDB document into plain JSON data (ObjectId -> str, datetime -> ISO string)."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, dict):
        return {k: serialize(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [serialize(v) for v in value]
    return value


def query_number(raw: str | None, default: float) -> float:
    """What JavaScript's `Number(raw) || default` gives for a query-string value: a missing,
    unreadable or zero value falls back to the default."""
    try:
        value = float(raw) if raw is not None and raw.strip() else 0.0
    except ValueError:
        value = 0.0
    return default if value != value or value == 0 else value
