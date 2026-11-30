"""/api/ai: ask, quiz, summarize, translate, speak. Same paths, bodies and replies as Express."""

from fastapi import APIRouter, Depends, Request

from app.auth import current_user_id
from app.deps import Db, Groq
from app.errors import ApiError
from app.logging import get_logger
from app.ratelimit import ai_limiter
from app.schemas.ai import AskBody, QuizBody, SpeakBody, SummarizeBody, TranslateBody
from app.services import ai as ai_service
from app.services.google_translate import TranslateNotConfigured, google_translate
from app.services.tts import TtsNotConfigured, TtsUpstream, synthesize

log = get_logger("nexusai.ai")

router = APIRouter(
    prefix="/ai", dependencies=[Depends(current_user_id), Depends(ai_limiter)], tags=["ai"]
)


async def _latest_articles(db, region: str) -> list[dict]:
    cursor = db["articles"].find({"region": region.lower()}).sort("publishedAt", -1).limit(8)
    return await cursor.to_list(8)


@router.post("/ask")
async def ask(body: AskBody, db: Db, groq: Groq):
    articles = await _latest_articles(db, body.region)
    answer = await ai_service.ask_about_news(groq, body.question, articles, body.region)
    return {"answer": answer, "region": body.region, "articlesUsed": len(articles)}


@router.post("/quiz")
async def quiz(body: QuizBody, db: Db, groq: Groq):
    articles = await _latest_articles(db, body.region)
    if not articles:
        raise ApiError(400, "No articles found. Fetch news first.")
    questions = await ai_service.generate_quiz(groq, articles, body.region, body.count)
    return {"region": body.region, "count": len(questions), "questions": questions}


@router.post("/summarize")
async def summarize(body: SummarizeBody, groq: Groq):
    return {"summary": await ai_service.summarize(groq, body.text)}


@router.post("/translate")
async def translate(body: TranslateBody, request: Request, groq: Groq):
    settings = request.app.state.settings
    key = settings.google_translate_api_key or settings.google_tts_api_key
    # Google Translate first; if it is not set up or fails, the Groq model translates instead.
    try:
        translated = await google_translate(request.app.state.http, key, body.text, body.targetLang)
        return {"translated": translated, "targetLang": body.targetLang, "provider": "google"}
    except TranslateNotConfigured:
        pass
    except Exception as exc:
        log.warning("google_translate_failed_using_ai", error=str(exc))
    translated = await ai_service.translate_text(groq, body.text, body.targetLang)
    return {"translated": translated, "targetLang": body.targetLang, "provider": "ai"}


@router.post("/speak")
async def speak(body: SpeakBody, request: Request):
    key = request.app.state.settings.google_tts_api_key
    try:
        audio = await synthesize(request.app.state.http, key, body.text, body.lang)
    except TtsNotConfigured as exc:
        raise ApiError(503, str(exc)) from exc
    except TtsUpstream as exc:
        log.error("tts_failed", error=str(exc))
        raise ApiError(502, "The voice service is unavailable right now.") from exc
    return {"audio": audio, "format": "mp3"}
