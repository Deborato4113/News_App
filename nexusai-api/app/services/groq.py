"""A small Groq client (the OpenAI-compatible chat endpoint) with the Express retry behaviour.

When the model's JSON is cut off by `max_tokens`, Groq answers 400 with `failed_generation`.
`chat` retries those once or twice with a bigger token budget and, if it still fails, raises a
clean 502 instead of leaking Groq's internal error body to the browser.
"""

import httpx2

from app.errors import ApiError
from app.logging import get_logger

log = get_logger("nexusai.groq")

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-20b"
MAX_TOKEN_BUDGET = 4096

INCOMPLETE_MESSAGE = (
    "The AI had trouble generating a complete response for this request. "
    "Try again, or ask for fewer items."
)


def _is_failed_generation(response: httpx2.Response) -> bool:
    return response.status_code == 400 and "failed_generation" in response.text.lower()


class GroqClient:
    def __init__(self, http: httpx2.AsyncClient, api_key: str, model: str = ""):
        self._http = http
        self._api_key = api_key
        self.model = model or DEFAULT_MODEL

    async def chat(
        self,
        prompt: str,
        *,
        json_mode: bool = False,
        max_tokens: int = 1024,
        retries: int = 1,
        temperature: float = 0.7,
        model: str | None = None,
    ) -> str:
        if not self._api_key:
            raise ApiError(503, "The AI service is not set up on this server.")

        tokens = max_tokens
        attempt = 0
        while True:
            body: dict = {
                "model": model or self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature,
                "max_tokens": tokens,
            }
            if json_mode:
                body["response_format"] = {"type": "json_object"}

            try:
                response = await self._http.post(
                    GROQ_URL, json=body, headers={"Authorization": f"Bearer {self._api_key}"}
                )
            except httpx2.HTTPError as exc:
                log.error("groq_unreachable", error=type(exc).__name__)
                raise ApiError(502, "The AI service is unavailable right now.") from exc

            if response.is_success:
                try:
                    return response.json()["choices"][0]["message"]["content"] or ""
                except (KeyError, IndexError, TypeError, ValueError) as exc:
                    log.error("groq_bad_response")
                    raise ApiError(502, "The AI service returned an unexpected response.") from exc

            if _is_failed_generation(response):
                if attempt < retries:
                    attempt += 1
                    tokens = int(min(tokens * 1.5, MAX_TOKEN_BUDGET))
                    log.warning("groq_failed_generation_retry", attempt=attempt, tokens=tokens)
                    continue
                raise ApiError(502, INCOMPLETE_MESSAGE)

            log.error("groq_error", status=response.status_code)
            if response.status_code == 429:
                raise ApiError(429, "The AI service is busy. Please try again in a moment.")
            raise ApiError(502, "The AI service is unavailable right now.")
