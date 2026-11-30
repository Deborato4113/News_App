"""Shared FastAPI dependencies."""

from typing import Annotated, Any

from fastapi import Depends, Request

from app.services.groq import GroqClient


def get_db(request: Request):
    return request.app.state.db


def get_groq(request: Request) -> GroqClient:
    settings = request.app.state.settings
    return GroqClient(request.app.state.http, settings.groq_api_key, settings.news_ai_model)


Db = Annotated[Any, Depends(get_db)]
Groq = Annotated[GroqClient, Depends(get_groq)]
