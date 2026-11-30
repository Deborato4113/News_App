import json

import httpx2

from tests.conftest import FakeDb, auth_header, make_settings

GROQ = "api.groq.com"
GOOGLE_TRANSLATE = "translation.googleapis.com"
GOOGLE_TTS = "texttospeech.googleapis.com"

ARTICLES = [
    {"region": "mumbai", "title": f"Headline {i}", "summary": f"Summary {i}", "publishedAt": i}
    for i in range(10)
] + [{"region": "delhi", "title": "Delhi story", "description": "Delhi desc", "publishedAt": 1}]


def groq_reply(content):
    return httpx2.Response(200, json={"choices": [{"message": {"content": content}}]})


def routes(handlers):
    """Build an http handler that dispatches on the host; records what was sent."""
    calls = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return handlers[request.url.host](request)

    return handler, calls


def post(client, path, body):
    return client.post(f"/api/ai{path}", json=body, headers=auth_header())


# ── ask ─────────────────────────────────────────────────────────────────────────────
def test_ask_uses_the_latest_articles_for_the_region(make_client):
    handler, calls = routes({GROQ: lambda r: groq_reply("It rained.")})
    db = FakeDb(articles=ARTICLES)
    client = make_client(make_settings(groq_api_key="k"), db, http_handler=handler)

    r = post(client, "/ask", {"question": "  What happened?  ", "region": "Mumbai"})

    assert r.status_code == 200
    assert r.json() == {"answer": "It rained.", "region": "Mumbai", "articlesUsed": 8}
    assert db["articles"].last_filter == {"region": "mumbai"}
    assert db["articles"].last_cursor.sort_args == ("publishedAt", -1)
    prompt = json.loads(calls[0].content)["messages"][0]["content"]
    assert "Question: What happened?" in prompt
    # newest first, 8 of the 10 Mumbai articles: the two oldest are left out
    assert "- Headline 9: Summary 9" in prompt
    assert "Headline 0" not in prompt


def test_ask_defaults_the_region_and_works_with_no_articles(make_client):
    handler, _ = routes({GROQ: lambda r: groq_reply("No news.")})
    client = make_client(make_settings(groq_api_key="k"), http_handler=handler)
    r = post(client, "/ask", {"question": "Anything new?"})
    assert r.json() == {"answer": "No news.", "region": "mumbai", "articlesUsed": 0}


def test_ask_validates_the_question(make_client):
    client = make_client()
    r = post(client, "/ask", {"question": "hi"})
    assert r.status_code == 400
    assert r.json() == {
        "message": "Validation failed",
        "errors": [{"field": "question", "message": "Question must be at least 3 characters"}],
    }
    assert post(client, "/ask", {}).json()["errors"] == [
        {"field": "question", "message": "Required"}
    ]
    assert post(client, "/ask", {"question": "x" * 501}).status_code == 400


def test_ask_without_a_groq_key_is_503(make_client):
    client = make_client(make_settings(groq_api_key=""))
    r = post(client, "/ask", {"question": "What happened?"})
    assert r.status_code == 503


# ── quiz ────────────────────────────────────────────────────────────────────────────
QUESTION = {
    "question": "Q?",
    "options": ["A) 1", "B) 2", "C) 3", "D) 4"],
    "answer": "B",
    "explanation": "Because.",
}


def test_quiz_returns_validated_questions(make_client):
    reply = json.dumps({"questions": [QUESTION, {"question": "broken"}, QUESTION]})
    handler, calls = routes({GROQ: lambda r: groq_reply(reply)})
    client = make_client(
        make_settings(groq_api_key="k"), FakeDb(articles=ARTICLES), http_handler=handler
    )

    r = post(client, "/quiz", {"region": "mumbai", "count": "3"})

    assert r.status_code == 200
    assert r.json() == {"region": "mumbai", "count": 2, "questions": [QUESTION, QUESTION]}
    body = json.loads(calls[0].content)
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 300 + 3 * 170
    assert "Generate 3 multiple-choice quiz questions" in body["messages"][0]["content"]


def test_quiz_accepts_a_bare_list_and_survives_bad_json(make_client):
    replies = iter([json.dumps([QUESTION]), "not json at all"])
    handler, _ = routes({GROQ: lambda r: groq_reply(next(replies))})
    client = make_client(
        make_settings(groq_api_key="k"), FakeDb(articles=ARTICLES), http_handler=handler
    )
    assert post(client, "/quiz", {}).json()["questions"] == [QUESTION]
    assert post(client, "/quiz", {}).json() == {"region": "mumbai", "count": 0, "questions": []}


def test_quiz_without_articles_is_400(make_client):
    client = make_client(make_settings(groq_api_key="k"))
    r = post(client, "/quiz", {"region": "nowhere"})
    assert r.status_code == 400
    assert r.json() == {"message": "No articles found. Fetch news first."}


def test_quiz_count_limits(make_client):
    client = make_client()
    assert post(client, "/quiz", {"count": 0}).status_code == 400
    assert post(client, "/quiz", {"count": 11}).status_code == 400
    assert post(client, "/quiz", {"count": 2.5}).status_code == 400


# ── summarize ───────────────────────────────────────────────────────────────────────
def test_summarize(make_client):
    handler, calls = routes({GROQ: lambda r: groq_reply("Short version.")})
    client = make_client(make_settings(groq_api_key="k"), http_handler=handler)
    r = post(client, "/summarize", {"text": "A long article about something. " * 3})
    assert r.json() == {"summary": "Short version."}
    assert json.loads(calls[0].content)["max_tokens"] == 256


def test_summarize_needs_20_characters(make_client):
    r = post(make_client(), "/summarize", {"text": "too short"})
    assert r.json()["errors"] == [
        {"field": "text", "message": "text must be at least 20 characters"}
    ]


# ── translate ───────────────────────────────────────────────────────────────────────
def google_ok(text="नमस्कार"):
    return httpx2.Response(200, json={"data": {"translations": [{"translatedText": f" {text} "}]}})


def test_translate_uses_google_first(make_client):
    handler, calls = routes({GOOGLE_TRANSLATE: lambda r: google_ok()})
    client = make_client(make_settings(google_translate_api_key="gk"), http_handler=handler)

    r = post(client, "/translate", {"text": "Hello", "targetLang": "Hindi"})

    assert r.json() == {"translated": "नमस्कार", "targetLang": "Hindi", "provider": "google"}
    assert calls[0].url.params["key"] == "gk"
    assert json.loads(calls[0].content) == {"q": "Hello", "target": "hi", "format": "text"}


def test_translate_reuses_the_tts_key_when_there_is_no_translate_key(make_client):
    handler, calls = routes({GOOGLE_TRANSLATE: lambda r: google_ok("Bonjour")})
    client = make_client(make_settings(google_tts_api_key="shared"), http_handler=handler)
    r = post(client, "/translate", {"text": "Hello", "targetLang": "French"})
    assert r.json()["provider"] == "google"
    assert calls[0].url.params["key"] == "shared"


def test_translate_falls_back_to_groq_without_a_google_key(make_client):
    handler, calls = routes({GROQ: lambda r: groq_reply("  Hola  ")})
    client = make_client(make_settings(groq_api_key="k"), http_handler=handler)

    r = post(client, "/translate", {"text": "Hello", "targetLang": "Spanish"})

    assert r.json() == {"translated": "Hola", "targetLang": "Spanish", "provider": "ai"}
    assert [c.url.host for c in calls] == [GROQ]
    prompt = json.loads(calls[0].content)["messages"][0]["content"]
    assert "into Spanish" in prompt
    assert "never add, complete or guess" in prompt
    assert 'ends mid-sentence or with "..."' in prompt


def test_translate_falls_back_to_groq_when_google_fails(make_client):
    handler, calls = routes(
        {
            GOOGLE_TRANSLATE: lambda r: httpx2.Response(403, json={"error": "denied"}),
            GROQ: lambda r: groq_reply("Hola"),
        }
    )
    client = make_client(
        make_settings(google_translate_api_key="gk", groq_api_key="k"), http_handler=handler
    )
    r = post(client, "/translate", {"text": "Hello", "targetLang": "Spanish"})
    assert r.json()["provider"] == "ai"
    assert [c.url.host for c in calls] == [GOOGLE_TRANSLATE, GROQ]


def test_translate_falls_back_when_google_is_unreachable(make_client):
    def down(request):
        raise httpx2.ConnectError("no route")

    handler, _ = routes({GOOGLE_TRANSLATE: down, GROQ: lambda r: groq_reply("Hola")})
    client = make_client(
        make_settings(google_translate_api_key="gk", groq_api_key="k"), http_handler=handler
    )
    assert (
        post(client, "/translate", {"text": "Hello", "targetLang": "Spanish"}).json()["provider"]
        == "ai"
    )


def test_translate_validates_language_and_text(make_client):
    client = make_client()
    r = post(client, "/translate", {"text": "Hello", "targetLang": "Klingon"})
    assert r.status_code == 400
    assert r.json()["errors"] == [
        {"field": "targetLang", "message": "targetLang is not a supported language"}
    ]
    r = post(client, "/translate", {"text": "hi", "targetLang": "Hindi"})
    assert r.json()["errors"][0]["message"] == "text must be at least 3 characters"
    assert (
        post(client, "/translate", {"text": "x" * 4001, "targetLang": "Hindi"}).status_code == 400
    )


def test_every_listed_language_is_accepted(make_client):
    from app.languages import NAMES

    handler, _ = routes({GOOGLE_TRANSLATE: lambda r: google_ok("x")})
    client = make_client(make_settings(google_translate_api_key="gk"), http_handler=handler)
    for name in NAMES:
        assert post(client, "/translate", {"text": "Hello", "targetLang": name}).status_code == 200


# ── speak ───────────────────────────────────────────────────────────────────────────
def test_speak_returns_base64_audio(make_client):
    handler, calls = routes(
        {GOOGLE_TTS: lambda r: httpx2.Response(200, json={"audioContent": "QUJD"})}
    )
    client = make_client(make_settings(google_tts_api_key="tk"), http_handler=handler)

    r = post(client, "/speak", {"text": "  নমস্কার  ", "lang": "bn-IN"})

    assert r.json() == {"audio": "QUJD", "format": "mp3"}
    body = json.loads(calls[0].content)
    assert body["input"] == {"text": "নমস্কার"}
    assert body["voice"] == {"languageCode": "bn-IN"}
    assert body["audioConfig"]["audioEncoding"] == "MP3"
    assert calls[0].url.params["key"] == "tk"


def test_speak_without_a_key_is_503(make_client):
    r = post(make_client(), "/speak", {"text": "hello", "lang": "en-IN"})
    assert r.status_code == 503
    assert r.json() == {"message": "Text-to-speech is not set up on this server."}


def test_speak_upstream_failures_are_502(make_client):
    for response in (
        httpx2.Response(403, json={}),
        httpx2.Response(200, json={}),
        httpx2.Response(200, text="not json"),
    ):
        handler, _ = routes({GOOGLE_TTS: lambda r, resp=response: resp})
        client = make_client(make_settings(google_tts_api_key="tk"), http_handler=handler)
        r = post(client, "/speak", {"text": "hello", "lang": "hi-IN"})
        assert r.status_code == 502
        assert r.json() == {"message": "The voice service is unavailable right now."}


def test_speak_validation(make_client):
    client = make_client()
    r = post(client, "/speak", {"text": "hello", "lang": "xx-XX"})
    assert r.json()["errors"] == [
        {"field": "lang", "message": "lang is not a supported voice language"}
    ]
    r = post(client, "/speak", {"text": "a" * 1501, "lang": "hi-IN"})
    assert r.json()["errors"][0]["message"] == "text is limited to 1500 characters"
    assert post(client, "/speak", {"text": "a", "lang": "hi-IN"}).status_code == 400
