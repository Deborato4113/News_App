"""Fetching, enriching and storing news: NewsAPI first, Google News RSS as the fallback.

The same flow as the Express `newsService`:
  1. ask NewsAPI; keep the result only if enough of it is really about the region;
  2. otherwise read Google News' RSS feed for the region;
  3. let the AI add a summary, category, sentiment and bias/fact-check notes (best effort);
  4. upsert by (title, region) so a re-fetch never duplicates an article.
"""

import html
import json
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx2
from defusedxml import ElementTree
from pymongo import ReturnDocument

from app.errors import ApiError
from app.logging import get_logger
from app.services.groq import GroqClient
from app.util import utcnow

log = get_logger("nexusai.news")

NEWSAPI_URL = "https://newsapi.org/v2/everything"
GOOGLE_RSS_URL = "https://news.google.com/rss/search"
CATEGORIES = ("Politics", "Business", "Technology", "Sports", "Weather", "Health", "General")
SENTIMENTS = ("pos", "neg", "neu")
BIAS_LEVELS = ("low", "medium", "high")

# Indian places get the Indian edition of Google News, which covers them far better.
INDIAN_LOCALE = re.compile(
    r"india|mumbai|delhi|bangalore|bengaluru|kolkata|chennai|hyderabad|pune|asansol|durgapur|"
    r"howrah|siliguri|patna|lucknow|jaipur|surat|ahmedabad|bhopal|nagpur|indore|vadodara|"
    r"coimbatore|visakhapatnam|rajkot|kerala|maharashtra|gujarat|bengal|odisha|bihar|punjab|"
    r"haryana|assam|jalpaiguri",
    re.IGNORECASE,
)


def is_relevant(articles: list[dict], region: str) -> bool:
    """True if at least 30% of the articles mention the region in their title or description."""
    if not articles:
        return False
    keyword = region.lower()
    hits = [
        a
        for a in articles
        if keyword in (a.get("title") or "").lower()
        or keyword in (a.get("description") or "").lower()
    ]
    return len(hits) / len(articles) >= 0.30


def parse_date(value) -> datetime:
    """A NewsAPI ISO date or an RSS (RFC 822) date; now if it cannot be read."""
    if isinstance(value, str) and value.strip():
        for parse in (datetime.fromisoformat, parsedate_to_datetime):
            try:
                parsed = parse(value.strip())
            except (ValueError, TypeError):
                continue
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return utcnow()


async def fetch_from_newsapi(
    http: httpx2.AsyncClient, api_key: str, region: str, page_size: int = 12
) -> list[dict]:
    response = await http.get(
        NEWSAPI_URL,
        params={
            "q": region,
            "language": "en",
            "sortBy": "publishedAt",
            "pageSize": page_size,
            "apiKey": api_key,
        },
        timeout=10,
    )
    data = response.json()
    if data.get("status") != "ok":
        raise RuntimeError(f"NewsAPI: {data.get('message')}")
    return [
        {
            "title": a["title"],
            "description": a.get("description") or "",
            "url": a.get("url"),
            "source": a.get("source") or {},
            "publishedAt": a.get("publishedAt"),
        }
        for a in data.get("articles") or []
        if a.get("title") and a["title"] != "[Removed]"
    ]


def _plain_text(markup: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", markup or ""))).strip()


def extract_source(title: str = "") -> str:
    """Google News titles look like "Headline - Source Name"."""
    parts = title.split(" - ")
    return parts[-1].strip() if len(parts) > 1 else "Google News"


def parse_rss(xml_text: str, limit: int = 12) -> list[dict]:
    root = ElementTree.fromstring(xml_text)
    articles = []
    for item in root.iter("item"):
        raw_title = (item.findtext("title") or "").strip()
        creator = item.findtext("{http://purl.org/dc/elements/1.1/}creator")
        description = _plain_text(item.findtext("description") or "")
        articles.append(
            {
                # Drop the "- Source Name" suffix from the headline.
                "title": re.sub(r"\s*-\s*[^-]+$", "", raw_title).strip(),
                "description": description,
                "url": (item.findtext("link") or "").strip(),
                "source": {"name": creator or extract_source(raw_title) or "Google News"},
                "publishedAt": item.findtext("pubDate"),
            }
        )
        if len(articles) >= limit:
            break
    return articles


async def fetch_from_google_rss(
    http: httpx2.AsyncClient, region: str, limit: int = 12
) -> list[dict]:
    locale = (
        {"hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
        if INDIAN_LOCALE.search(region)
        else {"hl": "en-US", "gl": "US", "ceid": "US:en"}
    )
    response = await http.get(GOOGLE_RSS_URL, params={"q": region, **locale}, timeout=10)
    response.raise_for_status()
    return parse_rss(response.text, limit)


def _enrichment_prompt(articles: list[dict], region: str) -> str:
    listing = "\n".join(
        f"{i + 1}. {a['title']}: {a.get('description') or ''}" for i, a in enumerate(articles)
    )
    return f"""You are a news enrichment AI for {region}.

For each article below, return a JSON object with an "articles" array (one object per article, same order):
{{
  "articles": [
    {{
      "index": 1,
      "summary": "2-3 sentence plain-English summary",
      "category": "Politics|Business|Technology|Sports|Weather|Health|General",
      "sentiment": "pos|neg|neu",
      "biasLevel": "low|medium|high",
      "factCheckNote": "one short sentence flagging an unverified or one-sided claim, or an empty string if the article reads as balanced and well-sourced"
    }}
  ]
}}

Guidance:
- biasLevel "high" means loaded language, one-sided framing, or a clear editorial slant presented as fact.
- factCheckNote should stay empty unless something genuinely looks unverified, rumor-based, or single-sourced.

Articles:
{listing}"""


async def enrich_articles(groq: GroqClient, articles: list[dict], region: str) -> list[dict]:
    text = await groq.chat(
        _enrichment_prompt(articles, region), json_mode=True, max_tokens=2048, temperature=0.3
    )
    try:
        parsed = json.loads(text)
    except ValueError:
        log.error("enrichment_json_unreadable")
        return []
    items = parsed.get("articles") if isinstance(parsed, dict) else None
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


async def fetch_and_enrich_news(
    http: httpx2.AsyncClient,
    groq: GroqClient,
    news_api_key: str,
    region: str,
    page_size: int = 12,
) -> list[dict]:
    raw: list[dict] = []
    used = "newsapi"

    try:
        found = await fetch_from_newsapi(http, news_api_key, region, page_size)
        if found and is_relevant(found, region):
            log.info("newsapi_ok", region=region, count=len(found))
            raw = found
        else:
            log.warning("newsapi_not_relevant_falling_back", region=region)
    except Exception as exc:
        log.warning("newsapi_failed_falling_back", region=region, error=str(exc))

    if not raw:
        try:
            raw = await fetch_from_google_rss(http, region, page_size)
            used = "google-rss"
            log.info("google_rss_ok", region=region, count=len(raw))
        except Exception as exc:
            log.error("google_rss_failed", region=region, error=str(exc))
            raise ApiError(502, f'Could not fetch news for "{region}" from any source.') from exc
    if not raw:
        raise ApiError(502, f'No articles found for "{region}".')

    enriched: list[dict] = []
    try:
        enriched = await enrich_articles(groq, raw, region)
    except Exception as exc:  # the news is still worth showing without the AI extras
        log.error("enrichment_failed_using_raw_articles", error=str(exc))

    by_index = {e.get("index"): e for e in enriched}
    result = []
    for i, article in enumerate(raw):
        meta = by_index.get(i + 1, {})
        category, sentiment, bias = (
            meta.get("category"),
            meta.get("sentiment"),
            meta.get("biasLevel"),
        )
        note = meta.get("factCheckNote")
        result.append(
            {
                "title": article["title"],
                "description": article["description"],
                "summary": meta.get("summary") or article["description"],
                "url": article["url"],
                "source": {"name": (article["source"] or {}).get("name")},
                "region": region.lower(),
                # Values outside the allowed lists would break the category filter and the UI.
                "category": category if category in CATEGORIES else "General",
                "sentiment": sentiment if sentiment in SENTIMENTS else "neu",
                "biasLevel": bias if bias in BIAS_LEVELS else "low",
                "factCheckNote": note if isinstance(note, str) else "",
                "publishedAt": parse_date(article["publishedAt"]),
                "fetchSource": used,
            }
        )
    return result


async def save_articles(db, articles: list[dict]) -> list[dict]:
    """Upsert by (title, region). A re-fetch refreshes the text but keeps likes, saves and flags."""
    saved = []
    now = utcnow()
    for article in articles:
        try:
            doc = await db["articles"].find_one_and_update(
                {"title": article["title"], "region": article["region"]},
                {
                    "$set": {**article, "fetchedAt": now, "updatedAt": now},
                    "$setOnInsert": {
                        "flagged": False,
                        "flagReason": "",
                        "likedBy": [],
                        "savedBy": [],
                        "createdAt": now,
                        "__v": 0,
                    },
                },
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
            if doc:
                saved.append(doc)
        except Exception as exc:  # a duplicate from a parallel fetch: skip it
            log.warning("article_not_saved", error=type(exc).__name__)
    return saved


async def refresh_region(
    *, db, http, groq: GroqClient, news_api_key: str, region: str, limit: int = 12
) -> list[dict]:
    """Fetch, enrich and store one region's news. Returns the stored articles."""
    fresh = await fetch_and_enrich_news(http, groq, news_api_key, region, limit)
    return await save_articles(db, fresh)
