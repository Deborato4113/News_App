"""A pretend internet for the news tests: NewsAPI, Google News RSS and Groq."""

import json

import httpx2

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>x</title>
<item><title>Monsoon floods hit Asansol - The Telegraph</title>
<link>https://news.example/1</link><pubDate>Tue, 24 Nov 2026 08:30:00 GMT</pubDate>
<description>&lt;a href="https://news.example/1"&gt;Monsoon floods hit Asansol&lt;/a&gt;&amp;nbsp;&amp;nbsp;&lt;font color="#6f6f6f"&gt;The Telegraph&lt;/font&gt;</description></item>
<item><title>Rail line reopens - Times of India</title><link>https://news.example/2</link>
<pubDate>Tue, 24 Nov 2026 09:00:00 GMT</pubDate><dc:creator>Staff Writer</dc:creator>
<description>Plain text</description></item>
<item><title>Third story - Source C</title><link>https://news.example/3</link></item>
</channel></rss>"""


def newsapi_payload(region="asansol", n=3, status="ok"):
    if status != "ok":
        return {"status": "error", "message": "rate limited"}
    articles = [
        {
            "title": f"{region.title()} story {i}",
            "description": f"About {region} number {i}",
            "url": f"https://api.example/{i}",
            "source": {"id": None, "name": "Wire"},
            "publishedAt": f"2026-11-24T0{i}:00:00Z",
        }
        for i in range(n)
    ]
    articles.append({"title": "[Removed]", "description": None, "url": "x", "source": {}})
    return {"status": "ok", "articles": articles}


def enrichment(n, **extra):
    return {
        "articles": [
            {
                "index": i + 1,
                "summary": f"Summary {i + 1}",
                "category": "Politics",
                "sentiment": "neg",
                "biasLevel": "high",
                "factCheckNote": "Single source.",
                **extra,
            }
            for i in range(n)
        ]
    }


class Internet:
    """Routes requests by host. Set `newsapi`/`rss`/`groq` to a payload, an int status, or an
    Exception to make that service misbehave. `calls` records what was asked."""

    def __init__(self, newsapi=None, rss=RSS, groq=None):
        self.newsapi = newsapi
        self.rss = rss
        self.groq = groq
        self.calls: list[httpx2.Request] = []

    def hosts(self, host: str) -> list[httpx2.Request]:
        return [r for r in self.calls if r.url.host == host]

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.calls.append(request)
        host = request.url.host
        if host == "newsapi.org":
            return self._answer(self.newsapi)
        if host == "news.google.com":
            return self._answer(self.rss, text=True)
        if host == "api.groq.com":
            payload = self.groq
            if isinstance(payload, dict):
                payload = {"choices": [{"message": {"content": json.dumps(payload)}}]}
            elif isinstance(payload, str):
                payload = {"choices": [{"message": {"content": payload}}]}
            return self._answer(payload)
        raise AssertionError(f"unexpected request to {request.url}")

    @staticmethod
    def _answer(payload, text=False):
        if isinstance(payload, Exception):
            raise payload
        if isinstance(payload, int):
            return httpx2.Response(payload, json={"error": "nope"})
        if payload is None:
            return httpx2.Response(500, json={"error": "not stubbed"})
        if text:
            return httpx2.Response(200, text=payload)
        return httpx2.Response(200, json=payload)
