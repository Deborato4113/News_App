"""The agent loop, driven by a scripted fake model and fake tools (no network, no database)."""

import asyncio
import json

import pytest

from app.services.agent_llm import LlmError
from app.services.agent_service import (
    DEFAULT_MAX_ROUNDS,
    MAX_CALLS_PER_ROUND,
    extract_json,
    parse_final,
    run_agent,
)
from tests.agent_fakes import (
    ARTICLES,
    CountArgs,
    ScriptedLlm,
    final_reply,
    make_tool,
    reply,
    text_reply,
    tool_call,
    tool_reply,
    toolset,
)

pytestmark = pytest.mark.anyio


async def run(llm, tools=None, **kw):
    kw.setdefault("question", "What is happening in Mumbai?")
    return await run_agent(llm=llm, tools=tools or toolset(), **kw)


# ── the basic loop ────────────────────────────────────────────────────────────────────────
async def test_picks_a_tool_reads_the_result_then_gives_a_cited_answer():
    llm = ScriptedLlm(
        tool_reply("search_news", {"query": "floods"}), final_reply("Floods hit.", [1])
    )
    result = await run(llm)

    assert result["answer"] == "Floods hit."
    assert result["stoppedReason"] == "answered"
    assert result["format"] == "json"
    assert result["sources"] == [{"title": "Mumbai floods", "url": "https://example.com/floods"}]
    assert [s["tool"] for s in result["steps"]] == ["search_news"]
    assert result["steps"][0]["ok"] is True
    assert result["rounds"] == 2
    assert result["totalTokens"] == 20


async def test_the_model_sees_ref_numbers_not_urls():
    llm = ScriptedLlm(tool_reply("search_news"), final_reply("x", [1]))
    await run(llm)
    tool_message = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    data = json.loads(tool_message["content"])
    assert [a["ref"] for a in data["articles"]] == [1, 2]
    assert "url" not in tool_message["content"]
    assert "example.com" not in tool_message["content"]


async def test_can_chain_several_tools_before_answering():
    llm = ScriptedLlm(
        tool_reply("search_news"), tool_reply("get_article", {}), final_reply("Done.", [])
    )
    tools = toolset(make_tool("search_news"), make_tool("get_article"))
    result = await run(llm, tools)
    assert [s["tool"] for s in result["steps"]] == ["search_news", "get_article"]
    assert result["rounds"] == 3


async def test_sends_the_system_prompt_the_question_and_the_tool_definitions():
    llm = ScriptedLlm(final_reply("hi"))
    await run(llm, question="Tell me about Delhi")
    call = llm.calls[0]
    system, user = call["messages"][0], call["messages"][-1]
    assert system["role"] == "system"
    assert "NexusAI" in system["content"] and "Today's date is 20" in system["content"]
    assert user == {"role": "user", "content": "Tell me about Delhi"}
    assert call["tools"][0]["function"]["name"] == "search_news"
    assert call["tool_choice"] == "auto"


# ── limits ──────────────────────────────────────────────────────────────────────────────
async def test_stops_after_the_maximum_number_of_model_calls():
    llm = ScriptedLlm(*[tool_reply("search_news", {"query": f"q{i}"}, f"c{i}") for i in range(10)])
    result = await run(llm)
    assert result["stoppedReason"] == "max_rounds"
    assert result["rounds"] == DEFAULT_MAX_ROUNDS
    assert len(llm.calls) == DEFAULT_MAX_ROUNDS
    assert result["format"] == "none"
    assert "step limit" in result["answer"]


async def test_switches_tools_off_on_the_final_round():
    llm = ScriptedLlm(*[tool_reply("search_news", {"query": f"q{i}"}, f"c{i}") for i in range(10)])
    await run(llm)
    assert [c["tool_choice"] for c in llm.calls] == ["auto"] * 4 + ["none"]


async def test_respects_a_custom_limit():
    llm = ScriptedLlm(*[tool_reply("search_news", {"query": f"q{i}"}, f"c{i}") for i in range(10)])
    result = await run(llm, max_rounds=2)
    assert len(llm.calls) == 2 and result["rounds"] == 2


async def test_stops_when_the_overall_time_budget_is_exceeded():
    clock = [0.0]

    async def slow(args):
        clock[0] += 60_000
        return ARTICLES

    llm = ScriptedLlm(tool_reply("search_news"), final_reply("never gets here"))
    result = await run(llm, toolset(make_tool(run=slow)), now=lambda: clock[0], deadline_ms=55_000)
    assert result["stoppedReason"] == "timeout"
    assert "taking too long" in result["answer"]
    assert len(llm.calls) == 1


async def test_refuses_an_identical_repeated_tool_call():
    calls = []

    async def counting(args):
        calls.append(args.query)
        return ARTICLES

    llm = ScriptedLlm(
        tool_reply("search_news", {"query": "x"}, "c1"),
        tool_reply("search_news", {"query": "x"}, "c2"),
        final_reply("ok"),
    )
    result = await run(llm, toolset(make_tool(run=counting)))
    assert calls == ["x"]
    assert result["steps"][1]["ok"] is False
    assert "already made this exact call" in result["steps"][1]["summary"]


# ── bad tool calls ──────────────────────────────────────────────────────────────────────
async def test_survives_an_unknown_tool_and_lets_the_model_recover():
    llm = ScriptedLlm(tool_reply("hack_the_planet"), final_reply("Recovered."))
    result = await run(llm)
    assert result["answer"] == "Recovered."
    assert result["steps"][0]["ok"] is False
    assert 'Unknown tool "hack_the_planet"' in result["steps"][0]["summary"]
    tool_message = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert "Available tools: search_news" in tool_message["content"]


async def test_survives_arguments_that_are_not_valid_json():
    llm = ScriptedLlm(tool_reply("search_news", "{not json"), final_reply("ok"))
    result = await run(llm)
    assert result["steps"][0]["ok"] is False
    assert "not valid JSON" in result["steps"][0]["summary"]


async def test_rejects_arguments_that_fail_validation_before_running_the_tool():
    ran = []

    async def run_it(args):
        ran.append(args)
        return {}

    llm = ScriptedLlm(tool_reply("count", {"n": "many"}), final_reply("ok"))
    result = await run(llm, toolset(make_tool("count", run=run_it, schema=CountArgs)))
    assert ran == []
    assert result["steps"][0]["summary"].startswith("Invalid arguments")
    assert "n:" in result["steps"][0]["summary"]


async def test_an_attacker_supplied_user_id_in_the_arguments_is_ignored():
    seen = []

    async def spy(args):
        seen.append(args.model_dump())
        return ARTICLES

    llm = ScriptedLlm(
        tool_reply("search_news", {"query": "x", "userId": "someone-else"}), final_reply("ok")
    )
    await run(llm, toolset(make_tool(run=spy)))
    assert seen == [{"query": "x"}]


async def test_a_tool_that_raises_does_not_leak_the_internal_error():
    async def boom(args):
        raise RuntimeError("mongo://secret@host exploded")

    llm = ScriptedLlm(tool_reply("search_news"), final_reply("Sorry."))
    result = await run(llm, toolset(make_tool(run=boom)))
    assert result["steps"][0]["ok"] is False
    assert "secret" not in json.dumps(result["steps"])
    tool_message = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert "secret" not in tool_message["content"]
    assert "failed unexpectedly" in tool_message["content"]


async def test_answers_every_tool_call_id_and_caps_how_many_run_in_one_step():
    ran = []

    async def run_it(args):
        ran.append(args.query)
        return ARTICLES

    calls = [tool_call("search_news", {"query": f"q{i}"}, f"c{i}") for i in range(5)]
    llm = ScriptedLlm(reply(tool_calls=calls), final_reply("ok"))
    result = await run(llm, toolset(make_tool(run=run_it)))

    assert len(ran) == MAX_CALLS_PER_ROUND
    sent = llm.calls[1]["messages"]
    answered = {m["tool_call_id"] for m in sent if m["role"] == "tool"}
    assert answered == {f"c{i}" for i in range(5)}
    assert [s["ok"] for s in result["steps"]] == [True, True, True, False, False]


async def test_a_tool_that_never_finishes_is_cancelled_and_the_model_can_still_answer():
    async def hang(args):
        await asyncio.sleep(30)

    llm = ScriptedLlm(tool_reply("search_news"), final_reply("Without it."))
    result = await run(llm, toolset(make_tool(run=hang)), tool_timeout_ms=50)
    assert result["answer"] == "Without it."
    assert "took too long" in result["steps"][0]["summary"]


# ── provider trouble ────────────────────────────────────────────────────────────────────
async def test_recovers_when_the_provider_rejects_a_malformed_tool_call():
    bad = LlmError(400, '{"error":{"code":"tool_use_failed"}}')
    llm = ScriptedLlm(bad, final_reply("Fine."))
    result = await run(llm)
    assert result["answer"] == "Fine."
    assert result["steps"][0]["summary"] == "Malformed tool call from the model"
    assert "malformed" in llm.calls[1]["messages"][-1]["content"]


async def test_genuine_provider_errors_propagate_to_the_caller():
    llm = ScriptedLlm(LlmError(500, "boom"))
    with pytest.raises(LlmError):
        await run(llm)


async def test_waits_for_the_time_the_provider_asks_for_then_retries():
    slept = []

    async def fake_sleep(ms):
        slept.append(ms)

    llm = ScriptedLlm(LlmError(429, "slow", retry_after=3), final_reply("Worth the wait."))
    result = await run(llm, sleep=fake_sleep)
    assert result["answer"] == "Worth the wait."
    assert slept == [3500]


async def test_does_not_wait_when_the_requested_delay_is_too_long():
    async def fake_sleep(ms):
        raise AssertionError("should not sleep")

    llm = ScriptedLlm(LlmError(429, "slow", retry_after=120))
    with pytest.raises(LlmError):
        await run(llm, sleep=fake_sleep)


async def test_gives_up_after_two_rate_limit_retries():
    async def fake_sleep(ms):
        pass

    llm = ScriptedLlm(LlmError(429, "slow", retry_after=1))
    with pytest.raises(LlmError):
        await run(llm, sleep=fake_sleep)
    assert len(llm.calls) == 3


async def test_gives_up_mid_call_when_the_model_is_slower_than_the_time_budget():
    async def hang(request):
        await asyncio.sleep(30)

    class Slow:
        async def chat(self, messages, tools, tool_choice="auto"):
            await hang(None)

    result = await run(Slow(), deadline_ms=100)
    assert result["stoppedReason"] == "timeout"


# ── the final answer ────────────────────────────────────────────────────────────────────
async def test_accepts_json_wrapped_in_a_code_fence():
    fenced = text_reply('```json\n{"answer": "Fenced.", "sources": []}\n```')
    result = await run(ScriptedLlm(fenced))
    assert result["answer"] == "Fenced." and result["format"] == "json"


async def test_retries_once_when_the_format_is_wrong_then_accepts_the_corrected_reply():
    llm = ScriptedLlm(text_reply("Here you go: not json"), final_reply("Now valid."))
    result = await run(llm)
    assert result["answer"] == "Now valid."
    assert len(llm.calls) == 2
    assert llm.calls[1]["tool_choice"] == "none"
    assert "not valid" in llm.calls[1]["messages"][-1]["content"]


async def test_retries_when_the_json_is_valid_but_does_not_match_the_schema():
    llm = ScriptedLlm(text_reply('{"reply": "wrong key"}'), final_reply("Right key."))
    assert (await run(llm))["answer"] == "Right key."


async def test_falls_back_to_plain_text_after_one_failed_retry_and_never_loops():
    llm = ScriptedLlm(text_reply("just prose"), text_reply("still prose"))
    result = await run(llm)
    assert result["format"] == "plain"
    assert result["answer"] == "still prose"
    assert result["sources"] == [] and result["followUps"] == []
    assert len(llm.calls) == 2


async def test_falls_back_to_plain_text_if_the_format_retry_hangs():
    class HangsOnRetry:
        calls = 0

        async def chat(self, messages, tools, tool_choice="auto"):
            self.calls += 1
            if self.calls == 1:
                return text_reply("prose answer")
            await asyncio.sleep(30)

    result = await run(HangsOnRetry(), deadline_ms=300)
    assert result["format"] == "plain" and result["answer"] == "prose answer"


async def test_handles_a_model_that_returns_nothing_at_all():
    result = await run(ScriptedLlm(reply(content=None)))
    assert result["format"] == "plain"
    assert "couldn't put together an answer" in result["answer"]


async def test_drops_cited_urls_the_model_was_never_shown_by_a_tool():
    shown = {"title": "Mumbai floods", "url": "https://example.com/floods"}
    invented = {"title": "Made up", "url": "https://evil.example/fake"}
    llm = ScriptedLlm(tool_reply("search_news"), final_reply("ok", [shown, invented]))
    result = await run(llm)
    assert result["sources"] == [shown]
    assert result["droppedSources"] == 1


async def test_a_javascript_link_makes_the_answer_invalid():
    bad = {"title": "x", "url": "javascript:alert(1)"}
    llm = ScriptedLlm(final_reply("ok", [bad]), final_reply("ok", [bad]))
    result = await run(llm)
    assert result["format"] == "plain"
    assert result["sources"] == []


async def test_drops_a_ref_number_that_no_tool_result_ever_had():
    llm = ScriptedLlm(tool_reply("search_news"), final_reply("ok", [1, 99]))
    result = await run(llm)
    assert len(result["sources"]) == 1 and result["droppedSources"] == 1


async def test_accepts_bracketed_numbers_and_lists_an_article_once():
    llm = ScriptedLlm(tool_reply("search_news"), final_reply("ok", ["[1]", "1", 1, "2"]))
    result = await run(llm)
    assert [s["url"] for s in result["sources"]] == [
        "https://example.com/floods",
        "https://example.com/smog/",
    ]


async def test_the_same_article_keeps_the_same_ref_across_tool_calls():
    llm = ScriptedLlm(
        tool_reply("search_news", {"query": "a"}, "c1"),
        tool_reply("search_news", {"query": "b"}, "c2"),
        final_reply("ok", [1]),
    )
    await run(llm)
    messages = [m for m in llm.calls[2]["messages"] if m["role"] == "tool"]
    first, second = (json.loads(m["content"]) for m in messages)
    assert [a["ref"] for a in first["articles"]] == [a["ref"] for a in second["articles"]]


async def test_returns_validated_follow_ups_and_drops_junk():
    llm = ScriptedLlm(
        final_reply("ok", followUps=["What next?", "", 5, "ab", "A fourth?", "Third?", "Fifth?"])
    )
    result = await run(llm)
    assert result["followUps"] == ["What next?", "A fourth?", "Third?"]


# ── parsing helpers ─────────────────────────────────────────────────────────────────────
def test_extract_json_finds_an_object_surrounded_by_chatter():
    assert extract_json('Sure! {"answer": "x"} Hope that helps.') == {"answer": "x"}


def test_extract_json_reports_non_json():
    assert extract_json("nope") is not dict
    assert parse_final("nope") is None


def test_parse_final_rejects_an_empty_answer_and_defaults_sources():
    assert parse_final('{"answer": "   "}') is None
    assert parse_final('{"answer": "ok"}').sources == []


def test_parse_final_takes_numbers_numeric_strings_and_links_but_not_javascript():
    ok = parse_final(
        json.dumps(
            {"answer": "a", "sources": [2, "[3]", {"title": "t", "url": "https://example.com/x"}]}
        )
    )
    assert ok is not None and ok.sources[:2] == [2, 3]
    assert parse_final(json.dumps({"answer": "a", "sources": [{"url": "javascript:1"}]})) is None
    assert parse_final(json.dumps({"answer": "a", "sources": list(range(1, 10))})) is None


# ── history ─────────────────────────────────────────────────────────────────────────────
async def test_places_earlier_turns_between_the_system_prompt_and_the_new_question():
    history = [
        {"role": "user", "content": "First question"},
        {"role": "assistant", "content": "First answer"},
    ]
    llm = ScriptedLlm(final_reply("ok"))
    await run(llm, history=history, question="Follow up?")
    roles = [m["role"] for m in llm.calls[0]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert llm.calls[0]["messages"][1]["content"] == "First question"


async def test_keeps_only_the_last_six_messages_and_never_lets_history_pick_a_privileged_role():
    history = [{"role": "system", "content": f"m{i}"} for i in range(8)]
    llm = ScriptedLlm(final_reply("ok"))
    await run(llm, history=history)
    sent = llm.calls[0]["messages"]
    assert len(sent) == 1 + 6 + 1
    assert [m["role"] for m in sent[1:-1]] == ["user"] * 6
    assert sent[1]["content"] == "m2"


# ── events, cancellation, trace ─────────────────────────────────────────────────────────
async def test_reports_each_model_call_and_tool_call_in_order():
    events = []
    llm = ScriptedLlm(tool_reply("search_news"), final_reply("ok", [1]))
    await run(llm, on_event=events.append)
    assert [e["type"] for e in events] == [
        "model_start", "model_done", "tool_start", "tool_done", "model_start", "model_done",
    ]  # fmt: skip
    assert events[0] == {"type": "model_start", "round": 1, "maxRounds": 5}
    assert events[3]["step"]["tool"] == "search_news"


async def test_a_listener_that_raises_does_not_break_the_agent():
    def bad(event):
        raise RuntimeError("listener bug")

    result = await run(ScriptedLlm(final_reply("fine")), on_event=bad)
    assert result["answer"] == "fine"


async def test_stops_before_spending_any_ai_call_when_the_client_has_already_gone():
    llm = ScriptedLlm(final_reply("never"))
    result = await run(llm, should_stop=lambda: True)
    assert result["stoppedReason"] == "cancelled" and llm.calls == []


async def test_stops_between_rounds_once_the_client_disconnects():
    gone = [False]

    async def leave(args):
        gone[0] = True
        return ARTICLES

    llm = ScriptedLlm(tool_reply("search_news"), final_reply("never"))
    result = await run(llm, toolset(make_tool(run=leave)), should_stop=lambda: gone[0])
    assert result["stoppedReason"] == "cancelled"
    assert len(llm.calls) == 1


async def test_records_one_trace_entry_per_model_call_with_the_model_that_answered():
    llm = ScriptedLlm(
        reply(tool_calls=[tool_call("search_news")], tokens=7, model="m-main"),
        reply(content=json.dumps({"answer": "ok"}), tokens=5, model="m-backup"),
    )
    result = await run(llm)
    assert [(t["round"], t["model"], t["tokens"], t["toolCalls"]) for t in result["trace"]] == [
        (1, "m-main", 7, 1),
        (2, "m-backup", 5, 0),
    ]
    assert result["models"] == ["m-main", "m-backup"]


# ── artifacts for the UI ────────────────────────────────────────────────────────────────
async def test_a_generated_quiz_reaches_the_ui_but_its_answers_are_hidden_from_the_model():
    quiz = {
        "topic": "floods",
        "difficulty": "easy",
        "questions": [{"question": "Q?", "answer": "B"}],
    }

    async def make_quiz(args):
        return quiz

    tool = make_tool(
        "generate_quiz",
        run=make_quiz,
        model_view=lambda r: {"topic": r["topic"], "questionCount": 1},
        artifact=lambda r: {"kind": "quiz", **r},
    )
    llm = ScriptedLlm(tool_reply("generate_quiz"), final_reply("Here is a quiz."))
    result = await run(llm, toolset(tool))
    assert result["artifacts"][0]["questions"] == quiz["questions"]
    tool_message = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert '"answer"' not in tool_message["content"]
    assert "questionCount" in tool_message["content"]


async def test_a_tool_whose_artifact_is_none_adds_nothing_for_the_ui():
    tool = make_tool("bookmark_article", artifact=lambda r: None)
    result = await run(
        ScriptedLlm(tool_reply("bookmark_article"), final_reply("ok")), toolset(tool)
    )
    assert result["artifacts"] == []


async def test_oversized_tool_results_are_truncated_before_going_back_to_the_model():
    async def huge(args):
        return {"blob": "x" * 20_000}

    llm = ScriptedLlm(tool_reply("search_news"), final_reply("ok"))
    await run(llm, toolset(make_tool(run=huge)))
    tool_message = next(m for m in llm.calls[1]["messages"] if m["role"] == "tool")
    assert tool_message["content"].endswith("…[truncated]")
    assert len(tool_message["content"]) < 4100
