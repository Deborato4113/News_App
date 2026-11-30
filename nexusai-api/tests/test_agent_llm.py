"""Model fallback for the agent's provider client (no network: a mock HTTP transport)."""

import json

import httpx2
import pytest

from app.services.agent_llm import (
    AgentLlm,
    LlmError,
    configured_models,
    flatten_tool_messages,
    is_fallback_worthy,
    is_tool_use_failed,
)

pytestmark = pytest.mark.anyio

OK = {
    "choices": [{"message": {"role": "assistant", "content": "hi"}}],
    "usage": {"total_tokens": 9},
}
TOOL_USE_FAILED = {"error": {"code": "tool_use_failed", "message": "bad tool call"}}


def make_llm(responses, models=("main", "backup"), key="k", clock=None):
    """`responses` maps a model name to a list of (status, body[, headers]) played in order."""
    sent: list[dict] = []
    queues = {m: list(r) for m, r in responses.items()}

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        sent.append(body)
        item = queues[body["model"]].pop(0)
        status, data, *rest = item
        return httpx2.Response(status, json=data, headers=rest[0] if rest else None)

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    kwargs = {"clock": clock} if clock else {}
    return AgentLlm(http, key, list(models), **kwargs), sent


MESSAGES = [{"role": "user", "content": "hi"}]
TOOLS = [{"type": "function", "function": {"name": "t"}}]


# ── configuration ───────────────────────────────────────────────────────────────────────
def test_defaults_to_a_primary_and_a_backup_model():
    assert configured_models() == ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]


def test_honours_agent_model_and_agent_fallback_model():
    assert configured_models("a", "b") == ["a", "b"]


def test_switches_the_fallback_off_only_with_an_explicit_none():
    assert configured_models("a", "none") == ["a"]
    assert configured_models("a", " OFF ") == ["a"]
    assert configured_models("a", "false") == ["a"]


def test_treats_blank_values_as_not_set():
    assert configured_models("  ", "  ") == ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]


def test_does_not_list_the_same_model_twice():
    assert configured_models("same", "same") == ["same"]


def test_fallback_worthy_errors():
    assert is_fallback_worthy(LlmError(429))
    assert is_fallback_worthy(LlmError(404))
    assert is_fallback_worthy(LlmError(503))
    assert is_fallback_worthy(LlmError(None, kind="timeout"))
    assert is_fallback_worthy(LlmError(None, kind="connection"))
    assert is_fallback_worthy(LlmError(400, json.dumps(TOOL_USE_FAILED)))
    assert not is_fallback_worthy(LlmError(400, "bad request"))
    assert not is_fallback_worthy(LlmError(401))
    assert not is_fallback_worthy(ValueError("x"))


def test_tool_use_failed_detection():
    assert is_tool_use_failed(LlmError(400, "Tool choice is none, but model called a tool"))
    assert not is_tool_use_failed(LlmError(500, "tool_use_failed"))


# ── calling the models ──────────────────────────────────────────────────────────────────
async def test_uses_the_main_model_and_reports_which_model_answered():
    llm, sent = make_llm({"main": [(200, OK)]})
    reply = await llm.chat(MESSAGES, TOOLS, "auto")
    assert reply.model == "main"
    assert reply.message["content"] == "hi"
    assert reply.usage == {"total_tokens": 9}
    assert sent[0]["tools"] == TOOLS and sent[0]["tool_choice"] == "auto"
    assert sent[0]["temperature"] == 0.2 and sent[0]["max_tokens"] == 3000


async def test_sends_tools_only_when_there_are_some():
    llm, sent = make_llm({"main": [(200, OK)]})
    await llm.chat(MESSAGES, [], "auto")
    assert "tools" not in sent[0] and "tool_choice" not in sent[0]


async def test_falls_back_to_the_backup_when_the_main_model_is_rate_limited():
    llm, _ = make_llm({"main": [(429, {})], "backup": [(200, OK)]})
    assert (await llm.chat(MESSAGES, TOOLS)).model == "backup"


async def test_falls_back_on_a_server_error_too():
    llm, _ = make_llm({"main": [(503, {})], "backup": [(200, OK)]})
    assert (await llm.chat(MESSAGES, TOOLS)).model == "backup"


async def test_does_not_fall_back_for_a_malformed_request():
    llm, sent = make_llm({"main": [(400, {"error": "bad"})], "backup": [(200, OK)]})
    with pytest.raises(LlmError) as err:
        await llm.chat(MESSAGES, TOOLS)
    assert err.value.status == 400
    assert [s["model"] for s in sent] == ["main"]


async def test_skips_a_rate_limited_model_until_its_retry_after_passes():
    now = [0.0]
    llm, sent = make_llm(
        {
            "main": [(429, {}, {"retry-after": "30"}), (200, OK)],
            "backup": [(200, OK), (200, OK)],
        },
        clock=lambda: now[0],
    )
    await llm.chat(MESSAGES, TOOLS)  # main 429 -> backup
    await llm.chat(MESSAGES, TOOLS)  # main still blocked -> straight to backup
    assert [s["model"] for s in sent] == ["main", "backup", "backup"]
    now[0] = 31
    assert (await llm.chat(MESSAGES, TOOLS)).model == "main"


async def test_throws_the_first_error_when_every_model_fails():
    llm, _ = make_llm({"main": [(500, {})], "backup": [(502, {})]})
    with pytest.raises(LlmError) as err:
        await llm.chat(MESSAGES, TOOLS)
    assert err.value.status == 500


async def test_still_tries_the_models_when_all_of_them_are_temporarily_blocked():
    llm, sent = make_llm(
        {
            "main": [(429, {}, {"retry-after": "60"}), (200, OK)],
            "backup": [(429, {}, {"retry-after": "60"})],
        }
    )
    with pytest.raises(LlmError):
        await llm.chat(MESSAGES, TOOLS)
    assert (await llm.chat(MESSAGES, TOOLS)).model == "main"
    assert len(sent) == 3


async def test_a_backup_that_404s_does_not_hide_the_main_models_429():
    llm, _ = make_llm({"main": [(429, {}, {"retry-after": "7"})], "backup": [(404, {})]})
    with pytest.raises(LlmError) as err:
        await llm.chat(MESSAGES, TOOLS)
    assert err.value.status == 429 and err.value.retry_after == 7


async def test_stops_calling_a_model_this_key_cannot_use():
    now = [0.0]
    llm, sent = make_llm(
        {"main": [(404, {})], "backup": [(200, OK), (200, OK)]}, clock=lambda: now[0]
    )
    await llm.chat(MESSAGES, TOOLS)
    await llm.chat(MESSAGES, TOOLS)
    assert [s["model"] for s in sent] == ["main", "backup", "backup"]


async def test_a_malformed_tool_call_from_one_model_falls_back_to_the_next():
    llm, _ = make_llm({"main": [(400, TOOL_USE_FAILED)], "backup": [(200, OK)]})
    assert (await llm.chat(MESSAGES, TOOLS, "auto")).model == "backup"


async def test_timeouts_and_connection_errors_fall_back():
    def handler(request):
        if json.loads(request.content)["model"] == "main":
            raise httpx2.ReadTimeout("slow")
        return httpx2.Response(200, json=OK)

    llm = AgentLlm(
        httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), "k", ["main", "backup"]
    )
    assert (await llm.chat(MESSAGES, TOOLS)).model == "backup"


async def test_no_tools_round_retries_the_same_model_with_tools_removed():
    llm, sent = make_llm({"main": [(400, TOOL_USE_FAILED), (200, OK)]})
    reply = await llm.chat(MESSAGES, TOOLS, "none")
    assert reply.model == "main"
    assert "tools" in sent[0] and "tools" not in sent[1]


async def test_last_resort_shows_tool_results_as_plain_text():
    history = [
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "function": {"name": "search_news"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": '{"count":1}'},
    ]
    llm, sent = make_llm({"main": [(400, TOOL_USE_FAILED), (400, TOOL_USE_FAILED), (200, OK)]})
    reply = await llm.chat(history, TOOLS, "none")
    assert reply.model == "main"
    assert all(m["role"] != "tool" for m in sent[2]["messages"])
    assert "Result of search_news" in sent[2]["messages"][-1]["content"]


def test_flatten_merges_consecutive_tool_results_and_keeps_normal_messages():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "assistant", "content": "thinking", "tool_calls": [
            {"id": "1", "function": {"name": "a"}}, {"id": "2", "function": {"name": "b"}}]},
        {"role": "tool", "tool_call_id": "1", "content": "r1"},
        {"role": "tool", "tool_call_id": "2", "content": "r2"},
        {"role": "user", "content": "q"},
    ]  # fmt: skip
    out = flatten_tool_messages(messages)
    assert [m["role"] for m in out] == ["system", "assistant", "user", "user"]
    assert out[2]["content"] == "Result of a: r1\nResult of b: r2"


async def test_a_missing_api_key_is_reported_not_sent():
    llm, sent = make_llm({}, key="")
    with pytest.raises(LlmError) as err:
        await llm.chat(MESSAGES, TOOLS)
    assert err.value.status == 401 and sent == []
