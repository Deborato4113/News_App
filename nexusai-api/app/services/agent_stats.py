"""Turns a list of AgentRun records into the numbers shown on the analytics panel.

Pure function, no database code: runs are dicts with status, steps, durationMs, totalTokens,
toolsUsed and feedback.
"""

from collections import Counter

from app.util import js_round


def compute_stats(runs: list[dict]) -> dict:
    total = len(runs)
    if not total:
        return {
            "totalRuns": 0,
            "avgDurationMs": 0,
            "avgSteps": 0,
            "avgTokens": 0,
            "successRate": 0,
            "topTools": [],
            "statusCounts": {},
            "feedback": {"up": 0, "down": 0, "rated": 0, "satisfactionPct": None},
        }

    def avg(key: str) -> int:
        return js_round(sum(r.get(key) or 0 for r in runs) / total)

    tool_counts: Counter = Counter()
    status_counts: dict[str, int] = {}
    up = down = 0
    for r in runs:
        up += r.get("feedback") == "up"
        down += r.get("feedback") == "down"
        status_counts[r["status"]] = status_counts.get(r["status"], 0) + 1
        tool_counts.update(r.get("toolsUsed") or [])

    rated = up + down
    return {
        "totalRuns": total,
        "avgDurationMs": avg("durationMs"),
        # "steps" = tool calls per question; one decimal so 1.4 does not show as 1.
        "avgSteps": js_round(sum(r.get("steps") or 0 for r in runs) / total * 10) / 10,
        "avgTokens": avg("totalTokens"),
        "successRate": js_round(status_counts.get("ok", 0) / total * 100),
        # most_common keeps first-seen order for ties, like a stable sort on a Map
        "topTools": [{"tool": t, "count": c} for t, c in tool_counts.most_common(5)],
        "statusCounts": status_counts,
        # Share of RATED answers that got a thumbs up (None until someone rates one).
        "feedback": {
            "up": up,
            "down": down,
            "rated": rated,
            "satisfactionPct": js_round(up / rated * 100) if rated else None,
        },
    }
