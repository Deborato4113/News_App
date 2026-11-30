"""Test doubles for the Ask NexusAI agent. Nothing here calls a real AI or a real database."""

import copy

from pydantic import BaseModel

from app.services.agent_llm import LlmReply
from app.services.agent_tools import Tool, ToolSet


def reply(content=None, tool_calls=None, tokens=10, model=None) -> LlmReply:
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return LlmReply(message, {"total_tokens": tokens}, model)


def tool_call(name, args=None, call_id=None) -> dict:
    """A tool request as the API sends it: `args` may be a dict (stringified) or a raw string."""
    import json

    return {
        "id": call_id or f"call_{name}",
        "type": "function",
        "function": {
            "name": name,
            "arguments": args if isinstance(args, str) else json.dumps(args or {}),
        },
    }


def tool_reply(name, args=None, call_id=None) -> LlmReply:
    return reply(tool_calls=[tool_call(name, args, call_id)])


def final_reply(answer, sources=None, **extra) -> LlmReply:
    import json

    return reply(content=json.dumps({"answer": answer, "sources": sources or [], **extra}))


def text_reply(text) -> LlmReply:
    return reply(content=text)


class ScriptedLlm:
    """Plays back a script, one entry per call. An entry can be a reply, an exception (raised) or
    a function(request) returning either. When the script runs out the LAST entry repeats."""

    def __init__(self, *script):
        self.script = script
        self.calls: list[dict] = []

    async def chat(self, messages, tools, tool_choice="auto"):
        self.calls.append(
            copy.deepcopy({"messages": messages, "tools": tools, "tool_choice": tool_choice})
        )
        entry = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        out = entry(self.calls[-1]) if callable(entry) else entry
        if isinstance(out, BaseException):
            raise out
        return out


class SearchArgs(BaseModel):
    query: str = "news"


class CountArgs(BaseModel):
    n: int


ARTICLES = {
    "count": 2,
    "articles": [
        {
            "id": "a" * 24,
            "title": "Mumbai floods",
            "date": "2026-11-28",
            "url": "https://example.com/floods",
        },
        {
            "id": "b" * 24,
            "title": "Delhi smog",
            "date": "2026-11-27",
            "url": "https://example.com/smog/",
        },
    ],
}


def make_tool(name="search_news", run=None, schema=SearchArgs, **hooks) -> Tool:
    async def default_run(args):
        return ARTICLES

    return Tool(
        name=name,
        description=f"test tool {name}",
        parameters={"type": "object", "properties": {}},
        schema=schema,
        run=run or default_run,
        summarize=hooks.pop("summarize", lambda r: "ok"),
        **hooks,
    )


def toolset(*tools: Tool) -> ToolSet:
    return ToolSet(list(tools) or [make_tool()])
