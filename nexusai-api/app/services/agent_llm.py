"""The only module that talks to the AI provider for the agent.

The agent loop just calls `llm.chat(messages, tools, tool_choice)`, so tests swap this for a fake
that plays back scripted replies: no network, no API key, no cost.

    chat(...) -> LlmReply(message, usage, model)

MODEL FALLBACK: every Groq model has its own rate-limit bucket. If the main model is rate-limited
(429), overloaded (5xx), missing for this key (404) or too slow, the same request goes to a second
model straight away. A model that said "retry in N seconds" is skipped until then.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx2

from app.logging import get_logger
from app.services.groq import GROQ_URL

log = get_logger("nexusai.agent_llm")

DEFAULT_PRIMARY = "openai/gpt-oss-20b"
# Same family as the main model, so a key that can use one can use the other.
DEFAULT_FALLBACK = "openai/gpt-oss-120b"
NOT_FOUND_BACKOFF_SECONDS = 60 * 60  # a model this key cannot use: do not retry for an hour
DEFAULT_RATE_LIMIT_BACKOFF_SECONDS = 20
CALL_TIMEOUT_SECONDS = 30  # a single model call must never hang the whole request


class LlmError(Exception):
    """A failed provider call. `status` is the HTTP status (None for timeouts and network errors)."""

    def __init__(
        self,
        status: int | None,
        message: str = "",
        *,
        kind: str = "http",
        retry_after: float | None = None,
    ):
        super().__init__(message or f"AI provider error ({status})")
        self.status = status
        self.kind = kind  # "http" | "timeout" | "connection"
        self.retry_after = retry_after
        self.body = message


@dataclass
class LlmReply:
    message: dict
    usage: dict | None = None
    model: str | None = None
    extra: dict = field(default_factory=dict)


def configured_models(agent_model: str = "", fallback: str = "") -> list[str]:
    """AGENT_MODEL overrides the main model. AGENT_FALLBACK_MODEL overrides the backup; "none",
    "off" or "false" switch the backup off. A blank value counts as not set."""
    primary = agent_model.strip() or DEFAULT_PRIMARY
    raw = fallback.strip()
    if raw == "":
        backup = DEFAULT_FALLBACK
    elif raw.lower() in {"none", "off", "false"}:
        backup = None
    else:
        backup = raw
    return [primary] if not backup or backup == primary else [primary, backup]


def is_tool_use_failed(err: Exception) -> bool:
    # Groq answers 400 "tool_use_failed" when the model writes a malformed tool call, or calls a
    # tool although tool_choice is "none". It is a model hiccup, not a bad request.
    return (
        isinstance(err, LlmError)
        and err.status == 400
        and re.search(r"tool_use_failed|tool choice is none", err.body or "", re.I) is not None
    )


def is_fallback_worthy(err: Exception) -> bool:
    if not isinstance(err, LlmError):
        return False
    if err.status in (429, 404) or (err.status is not None and err.status >= 500):
        return True
    return is_tool_use_failed(err) or err.kind in ("timeout", "connection")


def flatten_tool_messages(messages: list[dict]) -> list[dict]:
    """Rewrite tool calls and results as plain text. Last resort for the "answer now" round: with
    no tool messages in sight, the model has nothing left to try to call."""
    names = {
        c["id"]: (c.get("function") or {}).get("name", "tool")
        for m in messages
        for c in m.get("tool_calls") or []
    }
    out: list[dict] = []
    merged_last = False
    for m in messages:
        if m.get("role") == "tool":
            text = f"Result of {names.get(m.get('tool_call_id'), 'a tool')}: {m.get('content')}"
            if merged_last and out and out[-1]["role"] == "user":
                out[-1]["content"] += f"\n{text}"
            else:
                out.append({"role": "user", "content": text})
            merged_last = True
            continue
        merged_last = False
        if m.get("role") == "assistant" and m.get("tool_calls"):
            if m.get("content"):
                out.append({"role": "assistant", "content": m["content"]})
        else:
            out.append(m)
    return out


class AgentLlm:
    def __init__(
        self,
        http: httpx2.AsyncClient,
        api_key: str,
        models: list[str],
        *,
        clock: Callable[[], float] = time.monotonic,
        on_fallback: Callable[[dict], None] | None = None,
    ):
        self._http = http
        self._api_key = api_key
        self._models = models
        self._clock = clock
        self._on_fallback = on_fallback or (lambda info: None)
        self._blocked_until: dict[str, float] = {}

    # ── one call ────────────────────────────────────────────────────────────────────
    async def _call_once(self, model: str, messages, tools, tool_choice) -> LlmReply:
        if not self._api_key:
            raise LlmError(401, "GROQ_API_KEY is not set")
        body: dict = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,  # research assistant: favour consistency over creativity
            # Reasoning models spend part of this budget thinking before the visible reply, so
            # leave headroom or the final JSON is cut off mid-answer.
            "max_tokens": 3000,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice
        try:
            response = await self._http.post(
                GROQ_URL,
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=CALL_TIMEOUT_SECONDS,
            )
        except httpx2.TimeoutException as exc:
            raise LlmError(None, "AI request timed out", kind="timeout") from exc
        except httpx2.HTTPError as exc:
            raise LlmError(None, "AI request failed", kind="connection") from exc
        if not response.is_success:
            try:
                retry_after = float(response.headers.get("retry-after", ""))
            except ValueError:
                retry_after = None
            raise LlmError(response.status_code, response.text, retry_after=retry_after)
        try:
            data = response.json()
            return LlmReply(data["choices"][0]["message"], data.get("usage"), model)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LlmError(502, "AI returned an unexpected response") from exc

    async def _call_model(self, model: str, messages, tools, tool_choice) -> LlmReply:
        try:
            return await self._call_once(model, messages, tools, tool_choice)
        except LlmError as err:
            # "No more tools" round and the model still tried one: ask again with the tools
            # removed, so it can only write the final answer.
            if tool_choice == "none" and is_tool_use_failed(err):
                try:
                    return await self._call_once(model, messages, [], tool_choice)
                except LlmError as err2:
                    # Some models still call a tool because tool messages are in the history.
                    # Last resort: show them the results as plain text.
                    if not is_tool_use_failed(err2):
                        raise
                    return await self._call_once(
                        model, flatten_tool_messages(messages), [], tool_choice
                    )
            raise

    async def chat(self, messages: list[dict], tools: list[dict] | None, tool_choice: str = "auto"):
        now = self._clock()
        usable = [m for m in self._models if self._blocked_until.get(m, 0) <= now]
        order = usable or self._models  # never leave the list empty

        first_error: LlmError | None = None
        rate_limit_error: LlmError | None = (
            None  # kept so a later 404/5xx cannot hide its retry-after
        )
        for i, model in enumerate(order):
            try:
                return await self._call_model(model, messages, tools, tool_choice)
            except LlmError as err:
                if not is_fallback_worthy(err):
                    raise  # e.g. a malformed request: another model would fail the same way
                if err.status == 404:
                    self._blocked_until[model] = self._clock() + NOT_FOUND_BACKOFF_SECONDS
                if err.status == 429:
                    rate_limit_error = rate_limit_error or err
                    wait = err.retry_after if err.retry_after and err.retry_after > 0 else None
                    self._blocked_until[model] = self._clock() + (
                        wait or DEFAULT_RATE_LIMIT_BACKOFF_SECONDS
                    )
                first_error = first_error or err
                if i < len(order) - 1:
                    info = {"from": model, "to": order[i + 1], "status": err.status}
                    log.warning("agent_model_fallback", **info)
                    self._on_fallback(info)
        # Every model failed. Prefer the rate-limit error (the caller can wait it out).
        raise rate_limit_error or first_error  # type: ignore[misc]
