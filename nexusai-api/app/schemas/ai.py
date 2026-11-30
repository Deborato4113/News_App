"""Request bodies for /api/ai, with the limits and messages of the Express Zod schemas."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field

from app.languages import NAMES, SPEECH_LANGS


def _strip(value):
    return value.strip() if isinstance(value, str) else value


def trimmed(min_len: int, max_len: int, min_msg: str | None = None, max_msg: str | None = None):
    """A string that is trimmed first, then length-checked with the same messages Zod gave."""

    def check(value: str) -> str:
        if len(value) < min_len:
            raise ValueError(min_msg or f"String must contain at least {min_len} character(s)")
        if len(value) > max_len:
            raise ValueError(max_msg or f"String must contain at most {max_len} character(s)")
        return value

    return Annotated[str, BeforeValidator(_strip), AfterValidator(check)]


Region = trimmed(2, 60)


def one_of(allowed: tuple[str, ...], message: str):
    def check(value: str) -> str:
        if value not in allowed:
            raise ValueError(message)
        return value

    return Annotated[str, AfterValidator(check)]


SupportedLanguage = one_of(NAMES, "targetLang is not a supported language")
VoiceLanguage = one_of(SPEECH_LANGS, "lang is not a supported voice language")


class AskBody(BaseModel):
    question: trimmed(3, 500, "Question must be at least 3 characters")
    region: Region = "mumbai"


class QuizBody(BaseModel):
    region: Region = "mumbai"
    count: int = Field(5, ge=1, le=10)


class SummarizeBody(BaseModel):
    text: trimmed(20, 8000, "text must be at least 20 characters")


class TranslateBody(BaseModel):
    text: trimmed(3, 4000, "text must be at least 3 characters")
    targetLang: SupportedLanguage  # noqa: N815 - the React app sends camelCase


class SpeakBody(BaseModel):
    text: trimmed(
        2, 1500, "text must be at least 2 characters", "text is limited to 1500 characters"
    )
    lang: VoiceLanguage


class QuizQuestion(BaseModel):
    """One question as the model must return it; anything that does not fit is dropped."""

    question: str = Field(min_length=1)
    options: list[str] = Field(min_length=4, max_length=4)
    answer: Literal["A", "B", "C", "D"]
    explanation: str = ""
