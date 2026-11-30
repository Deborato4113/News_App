"""Translation through Google Cloud Translation (Basic, v2, REST).

Uses GOOGLE_TRANSLATE_API_KEY, or the text-to-speech key if it was created for both APIs.
Without a key it raises `TranslateNotConfigured` and the caller falls back to Groq.
"""

import httpx2

from app.languages import CODES

ENDPOINT = "https://translation.googleapis.com/language/translate/v2"


class TranslateError(Exception):
    pass


class TranslateNotConfigured(TranslateError):
    def __init__(self):
        super().__init__("Google Translate is not set up on this server.")


class TranslateUnsupported(TranslateError):
    pass


class TranslateUpstream(TranslateError):
    pass


async def google_translate(http: httpx2.AsyncClient, key: str, text: str, target_lang: str) -> str:
    if not key:
        raise TranslateNotConfigured
    target = CODES.get(target_lang)
    if not target:
        raise TranslateUnsupported(f"Unsupported language: {target_lang}")

    try:
        response = await http.post(
            ENDPOINT, params={"key": key}, json={"q": text, "target": target, "format": "text"}
        )
    except httpx2.HTTPError as exc:
        raise TranslateUpstream("Google Translate could not be reached.") from exc
    if not response.is_success:
        raise TranslateUpstream(f"Google Translate failed ({response.status_code}).")
    try:
        out = response.json()["data"]["translations"][0]["translatedText"]
    except (KeyError, IndexError, TypeError, ValueError):
        out = None
    if not out:
        raise TranslateUpstream("Google Translate returned no text.")
    return out.strip()
