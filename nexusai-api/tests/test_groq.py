import json

import httpx2
import pytest

from app.errors import ApiError
from app.services.groq import GroqClient

pytestmark = pytest.mark.anyio

OK = {"choices": [{"message": {"content": "hello"}}]}
FAILED_GENERATION = {
    "error": {"message": "x", "code": "json_validate_failed", "failed_generation": "{"}
}


def make_groq(responses, key="k", model=""):
    """A GroqClient whose HTTP calls return `responses` in order; `sent` records the bodies."""
    sent = []
    queue = list(responses)

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append((request, json.loads(request.content)))
        status, body = queue.pop(0)
        return httpx2.Response(status, json=body)

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return GroqClient(http, key, model), sent


async def test_returns_the_message_text_and_sends_the_expected_request():
    groq, sent = make_groq([(200, OK)])
    assert await groq.chat("Hi", max_tokens=300) == "hello"
    request, body = sent[0]
    assert request.headers["authorization"] == "Bearer k"
    assert body == {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "Hi"}],
        "temperature": 0.7,
        "max_tokens": 300,
    }


async def test_json_mode_and_custom_model():
    groq, sent = make_groq([(200, OK)], model="other/model")
    await groq.chat("Hi", json_mode=True)
    body = sent[0][1]
    assert body["response_format"] == {"type": "json_object"}
    assert body["model"] == "other/model"


async def test_retries_failed_generation_with_more_tokens():
    groq, sent = make_groq([(400, FAILED_GENERATION), (200, OK)])
    assert await groq.chat("Hi", max_tokens=1000, retries=1) == "hello"
    assert [b["max_tokens"] for _, b in sent] == [1000, 1500]


async def test_token_budget_is_capped_at_4096():
    groq, sent = make_groq([(400, FAILED_GENERATION)] * 3 + [(200, OK)])
    await groq.chat("Hi", max_tokens=3000, retries=3)
    assert [b["max_tokens"] for _, b in sent] == [3000, 4096, 4096, 4096]


async def test_gives_a_clean_502_when_retries_run_out():
    groq, sent = make_groq([(400, FAILED_GENERATION)] * 2)
    with pytest.raises(ApiError) as err:
        await groq.chat("Hi", retries=1)
    assert err.value.status_code == 502
    assert "had trouble generating a complete response" in err.value.message
    assert "failed_generation" not in err.value.message
    assert len(sent) == 2


async def test_other_400s_are_not_retried():
    groq, sent = make_groq([(400, {"error": {"message": "bad"}})])
    with pytest.raises(ApiError) as err:
        await groq.chat("Hi", retries=2)
    assert err.value.status_code == 502
    assert len(sent) == 1


async def test_rate_limit_from_groq_becomes_429():
    groq, _ = make_groq([(429, {"error": {"message": "slow"}})])
    with pytest.raises(ApiError) as err:
        await groq.chat("Hi")
    assert err.value.status_code == 429


async def test_missing_key_is_503_and_makes_no_request():
    groq, sent = make_groq([], key="")
    with pytest.raises(ApiError) as err:
        await groq.chat("Hi")
    assert err.value.status_code == 503
    assert sent == []


async def test_network_failure_is_502():
    def boom(request):
        raise httpx2.ConnectError("down")

    groq = GroqClient(httpx2.AsyncClient(transport=httpx2.MockTransport(boom)), "k")
    with pytest.raises(ApiError) as err:
        await groq.chat("Hi")
    assert err.value.status_code == 502


async def test_unexpected_response_shape_is_502():
    groq, _ = make_groq([(200, {"nothing": True})])
    with pytest.raises(ApiError) as err:
        await groq.chat("Hi")
    assert err.value.status_code == 502
