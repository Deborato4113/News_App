"""/api/quiz: record quiz attempts and read the user's history and streaks."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query

from app.auth import current_user_id
from app.deps import Db
from app.schemas.quiz import RecordAttemptBody
from app.util import js_round, serialize, to_object_id, utcnow

router = APIRouter(prefix="/quiz", dependencies=[Depends(current_user_id)], tags=["quiz"])


def _day(value: datetime) -> str:
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC).date().isoformat()


def _parse_limit(raw: str | None) -> int:
    """`Math.min(Math.max(Number(limit) || 20, 1), 100)`: junk or 0 means the default of 20."""
    try:
        value = float(raw) if raw is not None else 0.0
    except ValueError:
        value = 0.0
    if value != value or value == 0:  # NaN or zero
        value = 20
    return int(min(max(value, 1), 100))


def compute_quiz_stats(attempts: list[dict], today: datetime | None = None) -> dict:
    """Best and average score, and a day streak (consecutive UTC calendar days with at least one
    attempt). `attempts` need `score`, `total` and `createdAt`."""
    if not attempts:
        return {
            "totalAttempts": 0,
            "bestScorePct": 0,
            "averagePct": 0,
            "currentStreak": 0,
            "longestStreak": 0,
        }

    pcts = [a["score"] / a["total"] for a in attempts]
    # Unique attempt days, newest first.
    days_desc = sorted({_day(a["createdAt"]) for a in attempts}, reverse=True)

    # Current streak: walk back from today (or yesterday, if nothing was done today yet).
    today_date = (today or utcnow()).astimezone(UTC).date()
    cursor = (
        today_date if days_desc[0] == today_date.isoformat() else today_date - timedelta(days=1)
    )
    current = 0
    for day in days_desc:
        if day == cursor.isoformat():
            current += 1
            cursor -= timedelta(days=1)
        else:
            break

    # Longest streak ever: scan the unique days in ascending order.
    days_asc = days_desc[::-1]
    longest = run = 1
    for prev, nxt in zip(days_asc, days_asc[1:], strict=False):
        gap = (datetime.fromisoformat(nxt) - datetime.fromisoformat(prev)).days
        run = run + 1 if gap == 1 else 1
        longest = max(longest, run)

    return {
        "totalAttempts": len(attempts),
        "bestScorePct": js_round(max(pcts) * 100),
        "averagePct": js_round(sum(pcts) / len(pcts) * 100),
        "currentStreak": current,
        "longestStreak": longest,
    }


@router.post("/attempts", status_code=201)
async def record_attempt(body: RecordAttemptBody, db: Db, user_id: str = Depends(current_user_id)):
    now = utcnow()
    doc = {
        "user": to_object_id(user_id),
        "region": body.region.lower(),
        "score": body.score,
        "total": body.total,
        "createdAt": now,
        "updatedAt": now,
        "__v": 0,
    }
    result = await db["quizattempts"].insert_one(doc)
    return serialize({"_id": result.inserted_id, **doc})


@router.get("/attempts")
async def get_history(
    db: Db, limit: str | None = Query(None), user_id: str = Depends(current_user_id)
):
    n = _parse_limit(limit)
    cursor = db["quizattempts"].find({"user": to_object_id(user_id)}).sort("createdAt", -1).limit(n)
    return {"attempts": serialize(await cursor.to_list(n))}


@router.get("/stats")
async def get_stats(db: Db, user_id: str = Depends(current_user_id)):
    cursor = (
        db["quizattempts"]
        .find({"user": to_object_id(user_id)}, {"score": 1, "total": 1, "createdAt": 1})
        .sort("createdAt", -1)
    )
    return compute_quiz_stats(await cursor.to_list(None))
