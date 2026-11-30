from datetime import timedelta

from bson import ObjectId

from app.util import utcnow
from tests.conftest import FakeDb
from tests.helpers import headers_for, make_article, make_user


def admin_and_user():
    return make_user(role="admin", email="boss@example.com"), make_user()


def test_non_admins_and_anonymous_are_turned_away(make_client):
    admin, user = admin_and_user()
    client = make_client(db=FakeDb(users=[admin, user]))
    assert client.get("/api/admin/stats").status_code == 401
    r = client.get("/api/admin/stats", headers=headers_for(user))
    assert r.status_code == 403
    assert client.get("/api/admin/stats", headers=headers_for(admin)).status_code == 200
    ghost = headers_for({"_id": ObjectId()})
    assert client.get("/api/admin/articles", headers=ghost).status_code in (401, 403)


def test_stats(make_client):
    admin, user = admin_and_user()
    now = utcnow()
    articles = [
        make_article(region="india", category="tech", fetchedAt=now),
        make_article(region="india", category="sports", fetchedAt=now - timedelta(days=3)),
        make_article(region="japan", category="tech", fetchedAt=now, flagged=True),
    ]
    db = FakeDb(users=[admin, user], articles=articles, comments=[{"x": 1}, {"x": 2}])
    body = make_client(db=db).get("/api/admin/stats", headers=headers_for(admin)).json()
    assert body["totalUsers"] == 2 and body["totalArticles"] == 3
    assert body["articlesLast24h"] == 2 and body["flaggedCount"] == 1
    assert body["totalComments"] == 2
    assert body["byRegion"] == [{"region": "india", "count": 2}, {"region": "japan", "count": 1}]
    assert {"category": "tech", "count": 2} in body["byCategory"]


def test_article_list_paging_and_filters(make_client):
    admin, _ = admin_and_user()
    now = utcnow()
    articles = [
        make_article(
            title=f"a{i}",
            region="india" if i % 2 else "japan",
            fetchedAt=now - timedelta(minutes=i),
            flagged=i == 1,
        )
        for i in range(5)
    ]
    client = make_client(db=FakeDb(users=[admin], articles=articles))
    h = headers_for(admin)
    page = client.get("/api/admin/articles?limit=2&page=2", headers=h).json()
    assert [a["title"] for a in page["articles"]] == ["a2", "a3"]
    assert (page["total"], page["page"], page["pageSize"], page["totalPages"]) == (5, 2, 2, 3)
    flagged = client.get("/api/admin/articles?flagged=true", headers=h).json()
    assert [a["title"] for a in flagged["articles"]] == ["a1"]
    region = client.get("/api/admin/articles?region=JAPAN", headers=h).json()
    assert region["total"] == 3
    junk = client.get("/api/admin/articles?limit=abc&page=-4", headers=h).json()
    assert (junk["pageSize"], junk["page"]) == (20, 1)
    big = client.get("/api/admin/articles?limit=9999", headers=h).json()
    assert big["pageSize"] == 100


def test_flag_unflag_delete(make_client):
    admin, _ = admin_and_user()
    article, keep = make_article(), make_article(title="Keep")
    db = FakeDb(
        users=[admin],
        articles=[article, keep],
        comments=[{"article": article["_id"]}, {"article": keep["_id"]}],
    )
    client = make_client(db=db)
    h = headers_for(admin)
    base = f"/api/admin/articles/{article['_id']}"
    flagged = client.post(f"{base}/flag", json={"reason": "spam"}, headers=h)
    assert flagged.json()["flagged"] is True and flagged.json()["flagReason"] == "spam"
    assert client.post(f"{base}/flag", json={"reason": "x"}, headers=h).status_code == 400
    unflagged = client.post(f"{base}/unflag", headers=h).json()
    assert unflagged["flagged"] is False and unflagged["flagReason"] == ""
    assert client.delete(base, headers=h).json() == {"message": "Article deleted"}
    assert [a["title"] for a in db["articles"].docs] == ["Keep"]
    assert len(db["comments"].docs) == 1  # the article's comments went with it
    assert client.delete(base, headers=h).status_code == 404
    assert client.post(f"/api/admin/articles/{ObjectId()}/unflag", headers=h).status_code == 404
    assert client.delete("/api/admin/articles/zzz", headers=h).status_code == 400
