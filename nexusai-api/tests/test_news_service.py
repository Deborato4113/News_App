from datetime import UTC, datetime

import httpx2
import pytest

from app.errors import ApiError
from app.services import news
from app.services.groq import GroqClient
from tests.conftest import FakeDb
from tests.news_fakes import RSS, Internet, enrichment, newsapi_payload

pytestmark = pytest.mark.anyio


def client(internet: Internet):
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(internet))
    return http, GroqClient(http, "g-key")


async def fetch(internet, region="asansol", size=12):
    http, groq = client(internet)
    return await news.fetch_and_enrich_news(http, groq, "n-key", region, size)


def test_relevance_needs_30_percent_of_articles_to_mention_the_region():
    mention = {"title": "Asansol rains", "description": ""}
    other = {"title": "Cricket", "description": "nothing"}
    assert news.is_relevant([mention, other, other], "Asansol") is True  # 1/3 is enough
    assert news.is_relevant([mention, other, other, other], "asansol") is False
    assert news.is_relevant([{"title": "x", "description": "in ASANSOL today"}], "asansol")
    assert news.is_relevant([], "asansol") is False


def test_rss_parsing_strips_source_suffix_and_markup():
    items = news.parse_rss(RSS, limit=12)
    assert [i["title"] for i in items] == [
        "Monsoon floods hit Asansol",
        "Rail line reopens",
        "Third story",
    ]
    assert items[0]["description"] == "Monsoon floods hit Asansol The Telegraph"
    assert items[0]["source"] == {"name": "The Telegraph"}
    assert items[1]["source"] == {"name": "Staff Writer"}  # dc:creator wins
    assert items[0]["url"] == "https://news.example/1"
    assert len(news.parse_rss(RSS, limit=2)) == 2


def test_rss_with_an_entity_bomb_is_refused():
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        "<rss><channel><item><title>&b;</title></item></channel></rss>"
    )
    with pytest.raises(Exception, match="(?i)entit|forbidden"):
        news.parse_rss(bomb)


def test_dates_from_both_sources_and_junk():
    assert news.parse_date("2026-11-24T05:00:00Z") == datetime(2026, 11, 24, 5, tzinfo=UTC)
    assert news.parse_date("Tue, 24 Nov 2026 08:30:00 GMT") == datetime(
        2026, 11, 24, 8, 30, tzinfo=UTC
    )
    assert news.parse_date("garbage").tzinfo is not None
    assert news.parse_date(None).tzinfo is not None


async def test_uses_newsapi_when_relevant_and_enriches():
    internet = Internet(newsapi=newsapi_payload("asansol", 3), groq=enrichment(3))
    articles = await fetch(internet)
    assert len(articles) == 3  # the "[Removed]" one is dropped
    first = articles[0]
    assert first["title"] == "Asansol story 0"
    assert first["source"] == {"name": "Wire"}  # the provider's id is not stored
    assert (first["category"], first["sentiment"], first["biasLevel"]) == (
        "Politics",
        "neg",
        "high",
    )
    assert first["summary"] == "Summary 1" and first["factCheckNote"] == "Single source."
    assert first["fetchSource"] == "newsapi" and first["region"] == "asansol"
    assert first["publishedAt"] == datetime(2026, 11, 24, 0, tzinfo=UTC)
    assert internet.hosts("news.google.com") == []
    params = internet.hosts("newsapi.org")[0].url.params
    assert (params["q"], params["language"], params["sortBy"], params["pageSize"]) == (
        "asansol",
        "en",
        "publishedAt",
        "12",
    )


@pytest.mark.parametrize(
    "newsapi",
    [
        newsapi_payload("paris", 3),
        newsapi_payload(status="error"),
        500,
        httpx2.ConnectError("offline"),
        {"status": "ok", "articles": []},
    ],
    ids=["irrelevant", "error-status", "http-500", "unreachable", "empty"],
)
async def test_falls_back_to_google_rss(newsapi):
    internet = Internet(newsapi=newsapi, groq=enrichment(3))
    articles = await fetch(internet)
    assert [a["fetchSource"] for a in articles] == ["google-rss"] * 3
    assert articles[0]["title"] == "Monsoon floods hit Asansol"
    request = internet.hosts("news.google.com")[0]
    assert request.url.params["gl"] == "IN"  # Asansol is an Indian place


async def test_non_indian_regions_use_the_us_edition():
    internet = Internet(newsapi=500, groq=enrichment(3))
    await fetch(internet, region="tokyo")
    assert internet.hosts("news.google.com")[0].url.params["ceid"] == "US:en"


async def test_both_sources_failing_is_a_clear_error():
    internet = Internet(newsapi=500, rss=httpx2.ConnectError("offline"))
    with pytest.raises(ApiError) as caught:
        await fetch(internet)
    assert caught.value.message == 'Could not fetch news for "asansol" from any source.'
    with pytest.raises(ApiError, match="No articles"):
        await fetch(Internet(newsapi=500, rss="<rss><channel/></rss>"))


@pytest.mark.parametrize("groq", [500, "not json", {"nope": 1}, {"articles": "x"}])
async def test_ai_trouble_still_returns_the_plain_articles(groq):
    articles = await fetch(Internet(newsapi=newsapi_payload("asansol", 2), groq=groq))
    first = articles[0]
    assert first["summary"] == first["description"] == "About asansol number 0"
    assert (first["category"], first["sentiment"], first["biasLevel"]) == ("General", "neu", "low")
    assert first["factCheckNote"] == ""


async def test_out_of_range_ai_values_are_normalised():
    bad = enrichment(2, category="Astrology", sentiment="happy", biasLevel="extreme")
    bad["articles"][0]["factCheckNote"] = None
    articles = await fetch(Internet(newsapi=newsapi_payload("asansol", 2), groq=bad))
    assert (articles[0]["category"], articles[0]["sentiment"], articles[0]["biasLevel"]) == (
        "General",
        "neu",
        "low",
    )
    assert articles[0]["factCheckNote"] == ""


async def test_partial_ai_answer_matches_by_index():
    partial = {"articles": [{"index": 2, "summary": "Only the second", "category": "Sports"}]}
    articles = await fetch(Internet(newsapi=newsapi_payload("asansol", 2), groq=partial))
    assert articles[0]["summary"] == "About asansol number 0"
    assert (articles[1]["summary"], articles[1]["category"]) == ("Only the second", "Sports")


async def test_save_articles_upserts_and_keeps_social_data():
    from bson import ObjectId

    liker = ObjectId()
    db = FakeDb()
    batch = await fetch(Internet(newsapi=newsapi_payload("asansol", 2), groq=enrichment(2)))
    first = await news.save_articles(db, batch)
    assert len(first) == 2 and len(db["articles"].docs) == 2
    doc = db["articles"].docs[0]
    assert (doc["flagged"], doc["likedBy"], doc["__v"]) == (False, [], 0)
    assert doc["createdAt"] and doc["fetchedAt"]

    doc["likedBy"].append(liker)
    doc["flagged"] = True
    batch[0]["summary"] = "Rewritten"
    again = await news.save_articles(db, batch)
    assert len(db["articles"].docs) == 2  # same (title, region): updated, not duplicated
    assert again[0]["summary"] == "Rewritten"
    assert again[0]["likedBy"] == [liker] and again[0]["flagged"] is True


async def test_refresh_region_fetches_and_stores():
    http, groq = client(Internet(newsapi=newsapi_payload("asansol", 3), groq=enrichment(3)))
    db = FakeDb()
    saved = await news.refresh_region(
        db=db, http=http, groq=groq, news_api_key="k", region="Asansol", limit=3
    )
    assert len(saved) == 3 and len(db["articles"].docs) == 3
