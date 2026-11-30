from app.services.agent_stats import compute_stats


def test_no_runs_gives_zeroes():
    assert compute_stats([]) == {
        "totalRuns": 0, "avgDurationMs": 0, "avgSteps": 0, "avgTokens": 0, "successRate": 0,
        "topTools": [], "statusCounts": {},
        "feedback": {"up": 0, "down": 0, "rated": 0, "satisfactionPct": None},
    }  # fmt: skip


def test_averages_rates_and_top_tools():
    runs = [
        {"status": "ok", "steps": 2, "durationMs": 1000, "totalTokens": 100,
         "toolsUsed": ["search_news", "get_article"], "feedback": "up"},
        {"status": "ok", "steps": 1, "durationMs": 2000, "totalTokens": 200,
         "toolsUsed": ["search_news"], "feedback": "down"},
        {"status": "fallback", "steps": 0, "durationMs": 3001, "totalTokens": 301, "toolsUsed": []},
    ]  # fmt: skip
    stats = compute_stats(runs)
    assert stats["totalRuns"] == 3
    assert stats["avgDurationMs"] == 2000
    assert stats["avgSteps"] == 1
    assert stats["avgTokens"] == 200
    assert stats["successRate"] == 67
    assert stats["statusCounts"] == {"ok": 2, "fallback": 1}
    assert stats["topTools"] == [
        {"tool": "search_news", "count": 2},
        {"tool": "get_article", "count": 1},
    ]
    assert stats["feedback"] == {"up": 1, "down": 1, "rated": 2, "satisfactionPct": 50}


def test_steps_keep_one_decimal_and_half_rounds_up_like_javascript():
    runs = [{"status": "ok", "steps": s} for s in (1, 2, 2)]
    assert compute_stats(runs)["avgSteps"] == 1.7
    two = [{"status": "ok", "durationMs": 1}, {"status": "ok", "durationMs": 2}]
    assert (
        compute_stats(two)["avgDurationMs"] == 2
    )  # 1.5 rounds up, not to the even 2... and 2.5 would too


def test_only_five_tools_are_listed():
    runs = [{"status": "ok", "toolsUsed": [f"t{i}" for i in range(8)]}]
    assert len(compute_stats(runs)["topTools"]) == 5
