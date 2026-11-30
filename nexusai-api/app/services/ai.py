"""The news AI prompts (ask, quiz, summarize, translate), kept word-for-word from Express."""

import json

from pydantic import ValidationError

from app.logging import get_logger
from app.schemas.ai import QuizQuestion
from app.services.groq import GroqClient

log = get_logger("nexusai.ai")

DIFFICULTY_GUIDE = {
    "easy": "Easy: test recall of the main facts stated in the headlines.",
    "medium": 'Medium: mix recall with simple "why/what happened next" understanding.',
    "hard": "Hard: require connecting details across headlines; make wrong options plausible.",
}


def _headlines(articles: list[dict]) -> str:
    return "\n".join(
        f"- {a.get('title')}: {a.get('summary') or a.get('description')}" for a in articles[:8]
    )


async def ask_about_news(groq: GroqClient, question: str, articles: list[dict], region: str) -> str:
    prompt = f"""You are a helpful, concise news assistant for {region}.
Answer questions about today's current affairs using the provided context only.
Keep answers to 3-4 sentences. Be factual and neutral.

Today's headlines for {region}:
{_headlines(articles)}

Question: {question}"""
    return await groq.chat(prompt, max_tokens=512)


async def summarize(groq: GroqClient, text: str) -> str:
    prompt = f"Summarize this news article in 2-3 sentences:\n\n{text}"
    return await groq.chat(prompt, max_tokens=256, retries=0)


def parse_quiz(text: str) -> list[dict]:
    """Keep only well-formed questions; a reply that is not usable JSON gives an empty list."""
    try:
        parsed = json.loads(text)
    except ValueError:
        log.error("quiz_json_unparseable")
        return []
    items = parsed.get("questions") if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        return []
    questions = []
    for item in items:
        try:
            questions.append(QuizQuestion.model_validate(item).model_dump())
        except ValidationError:
            log.warning("quiz_question_dropped")
    return questions


async def generate_quiz(
    groq: GroqClient, articles: list[dict], region: str, count: int = 5, difficulty: str = "medium"
) -> list[dict]:
    guide = DIFFICULTY_GUIDE.get(difficulty, DIFFICULTY_GUIDE["medium"])
    prompt = f"""Generate {count} multiple-choice quiz questions based on these current affairs headlines for {region}.
{guide}

Return ONLY a valid JSON object:
{{
  "questions": [
    {{
      "question": "...",
      "options": ["A) ...", "B) ...", "C) ...", "D) ..."],
      "answer": "A",
      "explanation": "one sentence"
    }}
  ]
}}

Headlines:
{_headlines(articles)}"""
    # Each question runs roughly 120-150 tokens of JSON; scale the budget with the request so
    # nothing past ~7 questions is silently cut off, but stay well under the context limit.
    max_tokens = min(300 + count * 170, 4096)
    text = await groq.chat(prompt, json_mode=True, max_tokens=max_tokens, retries=2)
    return parse_quiz(text)


async def translate_text(groq: GroqClient, text: str, target_lang: str) -> str:
    prompt = (
        f"Translate the following news text into {target_lang}. "
        "Keep names, places and numbers accurate. Translate only what is written: never add, "
        "complete or guess missing words, dates or numbers. "
        'If the text ends mid-sentence or with "...", end your translation the same way, cut '
        "off at the same point. Return ONLY the translated text, nothing else.\n\n"
        f"Text:\n{text}"
    )
    return (await groq.chat(prompt, max_tokens=512)).strip()
