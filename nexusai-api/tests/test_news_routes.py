import json
from datetime import timedelta

import httpx2
from bson import ObjectId

from app.ratelimit import agent_limiter
from app.util import utcnow
from tests.conftest import FakeDb, make_settings
from tests.helpers import NOW, headers_for, make_article, make_user
from tests.news_fakes import Internet, enrichment, newsapi_payload

SETTINGS = dict(groq_api_key="g", news_api_key="n")


def fresh(**fields):
    now = utcnow()
    fields.setdefault("fetchedAt", now)
    fields.setdefault("publishedAt", now)
    return make_article(**fields)


def setup(*articles, **collections):
    me = make_user()
    return me, FakeDb(users=[me], articles=list(articles), **collections)


def client_for(make_client, db, internet=None):
    return make_client(make_settings(**SETTINGS), db, http_handler=internet)


# ---- feed ---------------------------------------------------------------------------------


def test_requires_login(make_client):
    client = make_client()
    for path in ("", "/search?q=x", "/trending", "/saved", "/read-ids", "/history", "/abc"):
        assert client.get(f"/api/news{path}").status_code == 401, path
    assert client.post("/api/news/refresh", json={}).status_code == 401


def test_feed_serves_the_cache_without_fetching(make_client):
    older = fresh(title="Older", region="mumbai", publishedAt=utcnow() - timedelta(hours=2))
    newer = fresh(title="Newer", region="mumbai")
    other = fresh(title="Pune news", region="pune")
    stale = make_article(title="Stale", region="mumbai", fetchedAt=utcnow() - timedelta(hours=1))
    me, db = setup(older, newer, other, stale)
    internet = Internet()  # any outbound call would fail the test
    r = client_for(make_client, db, internet).get("/api/news", headers=headers_for(me))
    body = r.json()
    assert (body["source"], body["count"], body["total"]) == ("cache", 2, 2)
    assert [a["title"] for a in body["articles"]] == ["Newer", "Older"]
    assert (body["page"], body["pageSize"], body["totalPages"]) == (1, 12, 1)
    assert internet.calls == []


def test_feed_filters_pages_and_normalises_input(make_client):
    arts = [
        fresh(
            title=f"t{i}",
            region="pune",
            category="Sports" if i < 3 else "Health",
            publishedAt=utcnow() - timedelta(minutes=i),
        )
        for i in range(5)
    ]
    me, db = setup(*arts)
    client, h = client_for(make_client, db), headers_for(me)
    page2 = client.get("/api/news?region=PUNE&limit=2&page=2", headers=h).json()
    assert [a["title"] for a in page2["articles"]] == ["t2", "t3"]
    assert (page2["total"], page2["totalPages"]) == (5, 3)
    sports = client.get("/api/news?region=pune&category=Sports", headers=h).json()
    assert sports["total"] == 3
    everything = client.get("/api/news?region=pune&category=All", headers=h).json()
    assert everything["total"] == 5
    odd = client.get("/api/news?region=pune&limit=abc&page=-3", headers=h).json()
    assert (odd["pageSize"], odd["page"]) == (12, 1)
    assert client.get("/api/news?region=pune&limit=500", headers=h).json()["pageSize"] == 50


def test_feed_articles_carry_my_like_and_save_flags_but_not_other_peoples_ids(make_client):
    me, other = make_user(), make_user(email="o@example.com")
    article = fresh(region="pune", likedBy=[me["_id"], other["_id"]], savedBy=[other["_id"]])
    db = FakeDb(users=[me, other], articles=[article])
    got = (
        client_for(make_client, db)
        .get("/api/news?region=pune", headers=headers_for(me))
        .json()["articles"][0]
    )
    assert (got["likeCount"], got["saveCount"], got["likedByMe"], got["savedByMe"]) == (
        2,
        1,
        True,
        False,
    )
    assert "likedBy" not in got and "savedBy" not in got
    assert got["id" if "id" in got else "_id"] == str(article["_id"])


def test_an_empty_cache_triggers_a_live_fetch_and_stores_the_result(make_client):
    me, db = setup()
    internet = Internet(newsapi=newsapi_payload("pune", 3), groq=enrichment(3))
    body = (
        client_for(make_client, db, internet)
        .get("/api/news?region=Pune&limit=3", headers=headers_for(me))
        .json()
    )
    assert (body["source"], body["count"], body["total"], body["totalPages"]) == ("live", 3, 3, 1)
    assert body["articles"][0]["category"] == "Politics"
    assert len(db["articles"].docs) == 3
    assert internet.hosts("newsapi.org")[0].url.params["pageSize"] == "3"
    assert db["articles"].docs[0]["region"] == "pune"


def test_live_fetch_failure_is_a_clean_error(make_client):
    me, db = setup()
    internet = Internet(newsapi=500, rss=httpx2.ConnectError("offline"))
    r = client_for(make_client, db, internet).get("/api/news?region=pune", headers=headers_for(me))
    assert r.status_code == 502
    assert r.json() == {"message": 'Could not fetch news for "pune" from any source.'}


def test_refresh(make_client):
    me, db = setup()
    internet = Internet(newsapi=newsapi_payload("pune", 2), groq=enrichment(2))
    client, h = client_for(make_client, db, internet), headers_for(me)
    body = client.post(
        "/api/news/refresh", json={"region": " Pune ", "limit": "2"}, headers=h
    ).json()
    assert (body["source"], body["count"]) == ("live", 2)
    bad = client.post("/api/news/refresh", json={"region": "x", "limit": 99}, headers=h)
    assert bad.status_code == 400
    assert {e["field"] for e in bad.json()["errors"]} == {"region", "limit"}
    internet.newsapi = newsapi_payload("mumbai", 1)
    internet.groq = enrichment(1)
    default = client.post("/api/news/refresh", json={}, headers=h).json()
    assert default["count"] == 1
    assert internet.hosts("newsapi.org")[-1].url.params["q"] == "mumbai"


# ---- search / trending ------------------------------------------------------------------------


def test_search(make_client):
    me, db = setup(
        make_article(title="Chip makers rally", summary="semiconductor boom"),
        make_article(title="Rain in Pune", summary="monsoon"),
    )
    client, h = client_for(make_client, db), headers_for(me)
    body = client.get("/api/news/search?q=%20semiconductor%20", headers=h).json()
    assert (body["query"], body["total"], body["totalPages"]) == (" semiconductor ", 1, 1)
    assert body["articles"][0]["title"] == "Chip makers rally"
    assert client.get("/api/news/search", headers=h).json() == {
        "message": "q (search query) is required"
    }
    assert client.get("/api/news/search?q=%20%20", headers=h).status_code == 400


def test_trending(make_client):
    now = utcnow()
    me, db = setup(
        make_article(region="pune", category="Sports", sentiment="pos", fetchedAt=now),
        make_article(region="pune", category="Sports", sentiment="neg", fetchedAt=now),
        make_article(region="pune", category="Health", sentiment="pos", fetchedAt=now),
        make_article(region="goa", category="Health", sentiment="pos", fetchedAt=now),
        make_article(region="pune", category="Health", fetchedAt=now - timedelta(hours=30)),
    )
    client, h = client_for(make_client, db), headers_for(me)
    body = client.get("/api/news/trending?region=Pune", headers=h).json()
    assert (body["region"], body["hours"], body["total"]) == ("Pune", 24, 3)
    assert body["byCategory"] == [
        {"category": "Sports", "count": 2},
        {"category": "Health", "count": 1},
    ]
    assert {"sentiment": "pos", "count": 2} in body["bySentiment"]
    everywhere = client.get("/api/news/trending", headers=h).json()
    assert (everywhere["region"], everywhere["total"]) == ("all", 4)
    wide = client.get("/api/news/trending?hours=48", headers=h).json()
    assert (wide["hours"], wide["total"]) == (48, 5)


# ---- saved, likes, reads ----------------------------------------------------------------------


def test_like_and_save_toggle_per_user(make_client):
    me, other = make_user(), make_user(email="o@example.com")
    article = make_article()
    db = FakeDb(users=[me, other], articles=[article])
    client = client_for(make_client, db)
    url = f"/api/news/{article['_id']}"
    assert client.post(f"{url}/like", headers=headers_for(me)).json() == {
        "liked": True,
        "likeCount": 1,
    }
    assert client.post(f"{url}/like", headers=headers_for(other)).json() == {
        "liked": True,
        "likeCount": 2,
    }
    assert client.post(f"{url}/like", headers=headers_for(me)).json() == {
        "liked": False,
        "likeCount": 1,
    }
    assert db["articles"].docs[0]["likedBy"] == [other["_id"]]
    assert client.post(f"{url}/save", headers=headers_for(me)).json() == {
        "saved": True,
        "saveCount": 1,
    }
    assert client.post(f"{url}/save", headers=headers_for(me)).json() == {
        "saved": False,
        "saveCount": 0,
    }


def test_like_save_read_and_get_reject_bad_ids(make_client):
    me, db = setup()
    client, h = client_for(make_client, db), headers_for(me)
    for action in ("like", "save", "read"):
        assert client.post(f"/api/news/zzz/{action}", headers=h).json() == {
            "message": "Invalid article id"
        }
        assert client.post(f"/api/news/{ObjectId()}/{action}", headers=h).json() == {
            "message": "Article not found"
        }
    assert client.get("/api/news/zzz", headers=h).status_code == 400
    assert client.get(f"/api/news/{ObjectId()}", headers=h).status_code == 404


def test_saved_list_is_mine_and_newest_first(make_client):
    me, other = make_user(), make_user(email="o@example.com")
    a = make_article(title="a", savedBy=[me["_id"]], fetchedAt=NOW)
    b = make_article(
        title="b", savedBy=[me["_id"], other["_id"]], fetchedAt=NOW + timedelta(hours=1)
    )
    c = make_article(title="c", savedBy=[other["_id"]])
    db = FakeDb(users=[me, other], articles=[a, b, c])
    body = client_for(make_client, db).get("/api/news/saved", headers=headers_for(me)).json()
    assert [x["title"] for x in body["articles"]] == ["b", "a"]
    assert body["total"] == 2 and body["articles"][0]["savedByMe"] is True
    assert (body["page"], body["pageSize"]) == (1, 20)


def test_mark_read_is_idempotent_and_feeds_read_ids_and_history(make_client):
    me, other = make_user(), make_user(email="o@example.com")
    a, b = make_article(title="a"), make_article(title="b")
    db = FakeDb(users=[me, other], articles=[a, b])
    client, h = client_for(make_client, db), headers_for(me)
    assert client.post(f"/api/news/{a['_id']}/read", headers=h).json() == {"ok": True}
    assert client.post(f"/api/news/{b['_id']}/read", headers=h).json() == {"ok": True}
    assert client.post(f"/api/news/{a['_id']}/read", headers=h).json() == {"ok": True}
    client.post(f"/api/news/{a['_id']}/read", headers=headers_for(other))
    assert len(db["readings"].docs) == 3  # one row per (user, article)
    assert client.get("/api/news/read-ids", headers=h).json() == {
        "ids": [str(a["_id"]), str(b["_id"])]  # most recently read first
    }
    history = client.get("/api/news/history", headers=h).json()
    assert history["total"] == 2
    assert [x["title"] for x in history["articles"]] == ["a", "b"]
    assert history["articles"][0]["readAt"].endswith("Z")
    assert "likedBy" not in history["articles"][0]


def test_history_skips_articles_that_expired(make_client):
    me = make_user()
    gone, kept = ObjectId(), make_article(title="kept")
    now = utcnow()
    db = FakeDb(
        users=[me],
        articles=[kept],
        readings=[
            {"user": me["_id"], "article": gone, "readAt": now},
            {"user": me["_id"], "article": kept["_id"], "readAt": now - timedelta(minutes=1)},
        ],
    )
    body = client_for(make_client, db).get("/api/news/history", headers=headers_for(me)).json()
    assert [x["title"] for x in body["articles"]] == ["kept"]
    assert body["total"] == 2


def test_get_one_article_and_static_routes_are_not_mistaken_for_ids(make_client):
    me = make_user()
    article = make_article(likedBy=[me["_id"]])
    db = FakeDb(users=[me], articles=[article])
    client, h = client_for(make_client, db), headers_for(me)
    got = client.get(f"/api/news/{article['_id']}", headers=h).json()
    assert got["title"] == "Chips rally" and got["likedByMe"] is True
    for path in ("saved", "read-ids", "history", "trending"):
        assert client.get(f"/api/news/{path}", headers=h).status_code == 200, path


def test_comment_routes_still_work_next_to_the_news_routes(make_client):
    me = make_user()
    article = make_article()
    db = FakeDb(users=[me], articles=[article])
    client, h = client_for(make_client, db), headers_for(me)
    made = client.post(f"/api/news/{article['_id']}/comments", json={"text": "hi"}, headers=h)
    assert made.status_code == 201
    assert client.get(f"/api/news/{article['_id']}/comments", headers=h).json()["count"] == 1
    assert client.delete(f"/api/news/comments/{made.json()['id']}", headers=h).status_code == 200


# ---- admin bulk refresh -----------------------------------------------------------------------


def test_admin_bulk_refresh_reports_each_region(make_client):
    admin, user = make_user(role="admin", email="a@example.com"), make_user()
    db = FakeDb(users=[admin, user])

    def handler(request):
        if request.url.host == "newsapi.org":
            q = request.url.params["q"]
            if q == "broken":
                return httpx2.Response(500)
            return httpx2.Response(200, json=newsapi_payload(q, 2))
        if request.url.host == "news.google.com":
            return httpx2.Response(500)
        return httpx2.Response(
            200, json={"choices": [{"message": {"content": json.dumps(enrichment(2))}}]}
        )

    client = client_for(make_client, db, handler)
    r = client.post(
        "/api/admin/refresh",
        json={"regions": ["pune", "broken", "goa"], "limit": 2},
        headers=headers_for(admin),
    )
    assert r.json()["results"] == [
        {"region": "pune", "count": 2, "ok": True},
        {
            "region": "broken",
            "ok": False,
            "error": 'Could not fetch news for "broken" from any source.',
        },
        {"region": "goa", "count": 2, "ok": True},
    ]
    assert len(db["articles"].docs) == 4
    assert (
        client.post(
            "/api/admin/refresh", json={"regions": ["pune"]}, headers=headers_for(user)
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/admin/refresh", json={"regions": []}, headers=headers_for(admin)
        ).status_code
        == 400
    )


# ---- the agent can now fetch live news ---------------------------------------------------------


def test_the_agent_fetches_live_news_for_a_region_it_has_nothing_on(make_client):
    agent_limiter._hits.clear()
    me = make_user()
    db = FakeDb(users=[me])
    agent_calls = []

    def handler(request):
        host = request.url.host
        if host == "newsapi.org":
            return httpx2.Response(200, json=newsapi_payload("pune", 2))
        body = json.loads(request.content)
        if "response_format" in body:  # the news enrichment call
            return httpx2.Response(
                200, json={"choices": [{"message": {"content": json.dumps(enrichment(2))}}]}
            )
        agent_calls.append(body)
        if len(agent_calls) == 1:
            call = {
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "search_news",
                    "arguments": json.dumps({"query": "pune", "region": "pune"}),
                },
            }
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
        else:
            message = {
                "role": "assistant",
                "content": json.dumps({"answer": "Found it.", "sources": [1]}),
            }
        return httpx2.Response(
            200, json={"choices": [{"message": message}], "usage": {"total_tokens": 5}}
        )

    client = client_for(make_client, db, handler)
    r = client.post(
        "/api/agent/ask", json={"question": "What is new in Pune?"}, headers=headers_for(me)
    )
    assert r.status_code == 200
    assert r.json()["sources"][0]["title"].startswith("Pune story")
    assert len(db["articles"].docs) == 2  # stored by the live refresh
