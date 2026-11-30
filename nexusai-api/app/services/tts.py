"""Text-to-speech through Google Cloud Text-to-Speech (REST).

Lets "Listen" work in Bengali, Hindi and the other languages even when the reader's own device
has no voice for them. Needs GOOGLE_TTS_API_KEY; without it the endpoint answers 503 and the app
falls back to the browser's own voices.
"""

import httpx2

ENDPOINT = "https://texttospeech.googleapis.com/v1/text:synthesize"


class TtsError(Exception):
    pass


class TtsNotConfigured(TtsError):
    def __init__(self):
        super().__init__("Text-to-speech is not set up on this server.")


class TtsUpstream(TtsError):
    pass


async def synthesize(http: httpx2.AsyncClient, key: str, text: str, language_code: str) -> str:
    """Return the speech as a base64-encoded MP3."""
    if not key:
        raise TtsNotConfigured
    try:
        response = await http.post(
            ENDPOINT,
            params={"key": key},
            json={
                "input": {"text": text},
                "voice": {"languageCode": language_code},
                "audioConfig": {"audioEncoding": "MP3", "speakingRate": 1},
            },
        )
    except httpx2.HTTPError as exc:
        raise TtsUpstream("Text-to-speech could not be reached.") from exc
    if not response.is_success:
        raise TtsUpstream(f"Text-to-speech request failed ({response.status_code}).")
    try:
        audio = response.json().get("audioContent")
    except ValueError:
        audio = None
    if not audio:
        raise TtsUpstream("Text-to-speech returned no audio.")
    return audio
