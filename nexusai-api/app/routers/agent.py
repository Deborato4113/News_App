"""/api/agent: the Ask NexusAI research agent (plain and streaming), feedback, the bookmark
confirm button, and usage stats. Same paths, bodies and replies as the Express backend."""

import asyncio
import json
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pymongo import ReturnDocument

from app.auth import current_user_id, require_admin
from app.deps import Db, get_groq
from app.errors import ApiError
from app.logging import get_logger
from app.ratelimit import agent_limiter
from app.routers.news import live_refresh
from app.schemas.agent import AskAgentBody, BookmarkBody, FeedbackBody
from app.services.agent_llm import AgentLlm, configured_models
from app.services.agent_service import run_agent
from app.services.agent_stats import compute_stats
from app.services.agent_tools import create_tools
from app.util import clip, to_object_id, utcnow

log = get_logger("nexusai.agent")

STATS_SAMPLE = 1000  # most recent runs considered for the analytics view
HEARTBEAT_SECONDS = 15  # keeps proxies from closing an idle event stream

router = APIRouter(prefix="/agent", tags=["agent"])
# Order matters: logged in -> rate limited (each question can cost several AI calls) -> body
# validated -> then the agent runs.
ask_dependencies = [Depends(current_user_id), Depends(agent_limiter)]

_background: set[asyncio.Task] = set()


def get_llm(request: Request) -> AgentLlm:
    settings = request.app.state.settings
    return AgentLlm(
        request.app.state.http,
        settings.groq_api_key,
        configured_models(settings.agent_model, settings.agent_fallback_model),
    )


async def record_run(db, data: dict) -> str | None:
    """Saving analytics must never break the user's answer. Returns the new run's id (so the UI
    can attach a thumbs up/down to it) or None if saving failed."""
    now = utcnow()
    doc = {
        "rounds": 0, "steps": 0, "toolsUsed": [], "durationMs": 0, "totalTokens": 0, "models": [],
        **data, "createdAt": now, "updatedAt": now, "__v": 0,
    }  # fmt: skip
    try:
        return str((await db["agentruns"].insert_one(doc)).inserted_id)
    except Exception:
        log.warning("agent_run_not_recorded", exc_info=True)
        return None


def provider_error(exc: Exception) -> dict:
    """Provider trouble becomes a clear, safe message (never the raw provider error)."""
    busy = getattr(exc, "status", None) == 429
    return {
        "status": 429 if busy else 502,
        "message": "The AI service is busy right now. Please try again in a minute."
        if busy
        else "The AI service is unavailable right now. Please try again shortly.",
    }


def _live_refresh(request: Request, db):
    """Lets the agent's tools fetch fresh news when the stored articles are missing or stale."""

    async def refresh(region: str) -> None:
        await live_refresh(request, db, region, 8)

    return refresh


async def run_for_user(
    *, request: Request, db, user_id: str, body: AskAgentBody, on_event=None, should_stop=None
) -> dict:
    """Run the agent for the logged-in user and return the JSON the UI needs. Used by both the
    plain and the streaming endpoint. Identity comes ONLY from the verified token."""
    user_oid = to_object_id(user_id)
    started = time.monotonic()
    try:
        tools = create_tools(
            user_id=user_id,
            db=db,
            groq=get_groq(request),
            refresh=_live_refresh(request, db),
        )
        result = await run_agent(
            question=body.question,
            history=[h.model_dump() for h in body.history],
            tools=tools,
            llm=get_llm(request),
            on_event=on_event,
            should_stop=should_stop,
        )
        status = (
            ("ok" if result["format"] == "json" else "fallback")
            if result["stoppedReason"] == "answered"
            else result["stoppedReason"]  # max_rounds | timeout | cancelled
        )
        run_id = await record_run(
            db,
            {
                "user": user_oid,
                "question": clip(body.question, 500),
                "status": status,
                "rounds": result["rounds"],
                "steps": len(result["steps"]),
                "toolsUsed": [s["tool"] for s in result["steps"]],
                "durationMs": result["durationMs"],
                "totalTokens": result["totalTokens"],
                "models": result["models"],
            },
        )
        artifacts = result["artifacts"]
        return {
            "runId": run_id,
            "answer": result["answer"],
            "sources": result["sources"],
            "followUps": result["followUps"] or [],
            "steps": result["steps"],
            # Both come from the tools' own results, never from text the AI wrote.
            "quiz": next((a for a in reversed(artifacts) if a["kind"] == "quiz"), None),
            "pendingActions": [a for a in artifacts if a["kind"] == "action"],
            "meta": {
                "rounds": result["rounds"],
                "durationMs": result["durationMs"],
                "totalTokens": result["totalTokens"],
                "stoppedReason": result["stoppedReason"],
                "format": result["format"],
                "models": result["models"],
                "trace": result["trace"],
            },
        }
    except Exception:
        await record_run(
            db,
            {
                "user": user_oid,
                "question": clip(body.question, 500),
                "status": "error",
                "durationMs": int((time.monotonic() - started) * 1000),
            },
        )
        log.error("agent_run_failed", exc_info=True)
        raise


@router.post("/ask", dependencies=ask_dependencies)
async def ask(
    body: AskAgentBody, request: Request, db: Db, user_id: str = Depends(current_user_id)
):
    try:
        return await run_for_user(request=request, db=db, user_id=user_id, body=body)
    except Exception as exc:
        err = provider_error(exc)
        raise ApiError(err["status"], err["message"]) from exc


def _sse(event: str, data: dict) -> bytes:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"event: {event}\ndata: {payload}\n\n".encode()


@router.post("/ask/stream", dependencies=ask_dependencies)
async def ask_stream(
    body: AskAgentBody, request: Request, db: Db, user_id: str = Depends(current_user_id)
):
    """Server-Sent Events: progress as it happens (model_start, tool_start, tool_done,
    model_done), then one final `result` event (the same JSON as /ask) or an `error` event. The
    browser reads it with fetch(), because EventSource can only GET and cannot send the token."""

    async def events():
        queue: asyncio.Queue = asyncio.Queue()
        client_gone = False

        async def worker():
            try:
                payload = await run_for_user(
                    request=request,
                    db=db,
                    user_id=user_id,
                    body=body,
                    on_event=lambda e: queue.put_nowait(("event", e["type"], e)),
                    should_stop=lambda: client_gone,
                )
                queue.put_nowait(("event", "result", payload))
            except Exception as exc:
                queue.put_nowait(("event", "error", provider_error(exc)))
            finally:
                queue.put_nowait(None)

        # Not cancelled when the browser leaves: the loop sees `client_gone` between rounds and
        # stops itself, so the run is still recorded as "cancelled".
        task = asyncio.create_task(worker())
        _background.add(task)
        task.add_done_callback(_background.discard)

        try:
            yield b": open\n\n"  # makes sure the response headers reach the browser at once
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), HEARTBEAT_SECONDS)
                except TimeoutError:
                    yield b": ping\n\n"
                    continue
                if item is None:
                    break
                _, name, data = item
                yield _sse(name, data)
        finally:
            # A close BEFORE the run finished means the browser went away: stop spending AI
            # tokens on its question.
            client_gone = True

    return StreamingResponse(
        events(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            # no-transform stops proxies and compression from buffering the stream
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # nginx: do not buffer
        },
    )


@router.patch("/runs/{run_id}/feedback", dependencies=[Depends(current_user_id)])
async def rate_run(
    run_id: str, body: FeedbackBody, db: Db, user_id: str = Depends(current_user_id)
):
    """A user can only rate their OWN runs: the owner is part of the query filter."""
    oid = to_object_id(run_id)
    if oid is None:
        raise ApiError(404, "Run not found")
    set_fields = {"updatedAt": utcnow()}
    update: dict = {"$set": set_fields}
    if body.rating == "none":
        update["$unset"] = {"feedback": 1}
    else:
        set_fields["feedback"] = body.rating
    run = await db["agentruns"].find_one_and_update(
        {"_id": oid, "user": to_object_id(user_id)},
        update,
        projection={"feedback": 1},
        return_document=ReturnDocument.AFTER,
    )
    if not run:
        raise ApiError(404, "Run not found")
    return {"feedback": run.get("feedback") or None}


@router.post("/actions/bookmark", dependencies=[Depends(current_user_id)])
async def confirm_bookmark(body: BookmarkBody, db: Db, user_id: str = Depends(current_user_id)):
    """The "Confirm" button behind the agent's bookmark_article proposal. The AI can never reach
    this: only the user's browser, with the user's own login. Idempotent: the filter skips
    articles this user already saved, so pressing Confirm twice saves once."""
    article_id = to_object_id(body.articleId)
    user_oid = to_object_id(user_id)
    result = await db["articles"].update_one(
        {"_id": article_id, "savedBy": {"$ne": user_oid}},
        {"$addToSet": {"savedBy": user_oid}, "$set": {"updatedAt": utcnow()}},
    )
    if result.matched_count:
        return {"saved": True, "alreadySaved": False}
    # Nothing matched: either the article does not exist, or it was already saved.
    if not await db["articles"].find_one({"_id": article_id}, {"_id": 1}):
        raise ApiError(404, "Article not found")
    return {"saved": True, "alreadySaved": True}


async def _stats_for(db, flt: dict) -> dict:
    cursor = (
        db["agentruns"]
        .find(
            flt,
            {
                "status": 1,
                "steps": 1,
                "durationMs": 1,
                "totalTokens": 1,
                "toolsUsed": 1,
                "feedback": 1,
            },
        )
        .sort("createdAt", -1)
        .limit(STATS_SAMPLE)
    )
    return compute_stats(await cursor.to_list(STATS_SAMPLE))


@router.get("/stats", dependencies=[Depends(current_user_id)])
async def my_stats(db: Db, user_id: str = Depends(current_user_id)):
    """The logged-in user's own runs."""
    return await _stats_for(db, {"user": to_object_id(user_id)})


@router.get("/stats/all", dependencies=[Depends(current_user_id), Depends(require_admin)])
async def all_stats(db: Db):
    """Admin only: everyone's runs, aggregated."""
    return await _stats_for(db, {})
