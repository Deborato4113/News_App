from datetime import timedelta

from bson import ObjectId

from app.news_view import annotate
from tests.conftest import FakeDb
from tests.helpers import NOW, headers_for, make_article, make_user


def col(user, name="Reading list", articles=(), minutes=0):
    return {
        "_id": ObjectId(),
        "user": user["_id"],
        "name": name,
        "articles": list(articles),
        "createdAt": NOW,
        "updatedAt": NOW + timedelta(minutes=minutes),
    }


def test_annotate_replaces_id_lists_with_counts_and_my_flags():
    me, other = "a" * 24, "b" * 24
    doc = {
        "_id": ObjectId(),
        "title": "T",
        "likedBy": [ObjectId(me), ObjectId(other)],
        "savedBy": [ObjectId(other)],
    }
    out = annotate(doc, me)
    assert "likedBy" not in out and "savedBy" not in out
    assert (out["likeCount"], out["saveCount"], out["likedByMe"], out["savedByMe"]) == (
        2,
        1,
        True,
        False,
    )
    assert isinstance(out["_id"], str)
    anon = annotate({"title": "T"}, None)
    assert (anon["likeCount"], anon["likedByMe"], anon["savedByMe"]) == (0, False, False)


def test_list_collections_newest_updated_first_and_only_mine(make_client):
    me, other = make_user(), make_user(email="o@example.com")
    a, b = ObjectId(), ObjectId()
    db = FakeDb(collections=[col(me, "Old", [a]), col(me, "New", [a, b], 5), col(other, "Theirs")])
    r = make_client(db=db).get("/api/library/collections", headers=headers_for(me))
    got = r.json()["collections"]
    assert [c["name"] for c in got] == ["New", "Old"]
    assert got[0]["count"] == 2 and got[0]["articleIds"] == [str(a), str(b)]


def test_create_collection(make_client):
    me = make_user()
    db = FakeDb()
    client = make_client(db=db)
    r = client.post("/api/library/collections", json={"name": "  Space "}, headers=headers_for(me))
    assert r.status_code == 201
    assert r.json()["collection"]["name"] == "Space"
    assert r.json()["collection"]["count"] == 0
    assert db["collections"].docs[0]["__v"] == 0
    dup = client.post("/api/library/collections", json={"name": "Space"}, headers=headers_for(me))
    assert (dup.status_code, dup.json()["message"]) == (
        409,
        "You already have a collection with that name.",
    )
    blank = client.post("/api/library/collections", json={"name": " "}, headers=headers_for(me))
    assert blank.status_code == 400
    assert (
        client.post(
            "/api/library/collections", json={"name": "x" * 41}, headers=headers_for(me)
        ).status_code
        == 400
    )


def test_two_users_can_share_a_collection_name(make_client):
    a, b = make_user(), make_user(email="b@example.com")
    client = make_client(db=FakeDb())
    for u in (a, b):
        r = client.post("/api/library/collections", json={"name": "News"}, headers=headers_for(u))
        assert r.status_code == 201


def test_collection_limit_is_20(make_client):
    me = make_user()
    db = FakeDb(collections=[col(me, f"c{i}") for i in range(20)])
    r = make_client(db=db).post(
        "/api/library/collections", json={"name": "one more"}, headers=headers_for(me)
    )
    assert (r.status_code, r.json()["message"]) == (400, "You can have up to 20 collections.")


def test_rename_and_delete_are_owner_only(make_client):
    me, other = make_user(), make_user(email="o@example.com")
    mine, theirs = col(me, "Mine"), col(other, "Theirs")
    db = FakeDb(collections=[mine, theirs, col(me, "Taken")])
    client = make_client(db=db)
    h = headers_for(me)
    ok = client.patch(
        f"/api/library/collections/{mine['_id']}", json={"name": "Renamed"}, headers=h
    )
    assert ok.json()["collection"]["name"] == "Renamed"
    clash = client.patch(
        f"/api/library/collections/{mine['_id']}", json={"name": "Taken"}, headers=h
    )
    assert clash.status_code == 409
    assert (
        client.patch(
            f"/api/library/collections/{theirs['_id']}", json={"name": "Hijack"}, headers=h
        ).status_code
        == 404
    )
    assert client.delete(f"/api/library/collections/{theirs['_id']}", headers=h).status_code == 404
    assert client.delete(f"/api/library/collections/{mine['_id']}", headers=h).json() == {
        "ok": True
    }
    assert client.delete("/api/library/collections/nope", headers=h).json() == {
        "message": "Invalid collection id"
    }


def test_add_and_remove_articles(make_client):
    me = make_user()
    article, c = make_article(), None
    c = col(me)
    db = FakeDb(articles=[article], collections=[c])
    client = make_client(db=db)
    h = headers_for(me)
    url = f"/api/library/collections/{c['_id']}/articles/{article['_id']}"
    first = client.post(url, headers=h)
    assert first.json()["collection"]["articleIds"] == [str(article["_id"])]
    again = client.post(url, headers=h)
    assert again.json()["collection"]["count"] == 1  # no duplicates
    gone = client.delete(url, headers=h)
    assert gone.json()["collection"]["count"] == 0
    assert client.post(
        f"/api/library/collections/{c['_id']}/articles/{ObjectId()}", headers=h
    ).json() == {"message": "Article not found"}
    assert client.post(
        f"/api/library/collections/{ObjectId()}/articles/{article['_id']}", headers=h
    ).json() == {"message": "Collection not found"}
    assert client.post(
        f"/api/library/collections/x/articles/{article['_id']}", headers=h
    ).json() == {"message": "Invalid id"}


def test_a_collection_holds_at_most_200_articles(make_client):
    me = make_user()
    article = make_article()
    full = col(me, articles=[ObjectId() for _ in range(200)])
    r = make_client(db=FakeDb(articles=[article], collections=[full])).post(
        f"/api/library/collections/{full['_id']}/articles/{article['_id']}",
        headers=headers_for(me),
    )
    assert (r.status_code, r.json()["message"]) == (400, "A collection holds up to 200 articles.")


def test_collection_articles_are_newest_added_first_and_skip_expired_ones(make_client):
    me = make_user()
    a1, a2 = make_article(title="one"), make_article(title="two")
    expired = ObjectId()
    c = col(me, articles=[a1["_id"], expired, a2["_id"]])
    a2["likedBy"] = [me["_id"]]
    client = make_client(db=FakeDb(articles=[a1, a2], collections=[c]))
    r = client.get(f"/api/library/collections/{c['_id']}/articles", headers=headers_for(me))
    body = r.json()
    assert [a["title"] for a in body["articles"]] == ["two", "one"]
    assert body["articles"][0]["likedByMe"] is True
    assert "likedBy" not in body["articles"][0]
    assert body["collection"]["count"] == 3  # the stale id is still listed, like before
    other = headers_for(make_user())
    assert (
        client.get(f"/api/library/collections/{c['_id']}/articles", headers=other).status_code
        == 404
    )


def test_notes_upsert_list_and_delete(make_client):
    me = make_user()
    article = make_article()
    db = FakeDb(articles=[article])
    client = make_client(db=db)
    h = headers_for(me)
    url = f"/api/library/notes/{article['_id']}"
    first = client.put(url, json={"text": " remember this "}, headers=h)
    assert first.json()["note"]["text"] == "remember this"
    assert first.json()["note"]["articleId"] == str(article["_id"])
    client.put(url, json={"text": "edited"}, headers=h)
    assert len(db["notes"].docs) == 1
    assert db["notes"].docs[0]["__v"] == 0 and "createdAt" in db["notes"].docs[0]
    listed = client.get("/api/library/notes", headers=h).json()["notes"]
    assert [(n["articleId"], n["text"]) for n in listed] == [(str(article["_id"]), "edited")]
    assert client.delete(url, headers=h).json() == {"ok": True}
    assert client.delete(url, headers=h).json() == {"ok": True}  # deleting twice is fine
    assert db["notes"].docs == []


def test_note_rules(make_client):
    me = make_user()
    article = make_article()
    client = make_client(db=FakeDb(articles=[article]))
    h = headers_for(me)
    url = f"/api/library/notes/{article['_id']}"
    assert client.put(url, json={"text": " "}, headers=h).json()["errors"][0]["message"] == (
        "Write something first"
    )
    long = client.put(url, json={"text": "x" * 501}, headers=h)
    assert long.json()["errors"][0]["message"] == "Notes are limited to 500 characters"
    assert (
        client.put(f"/api/library/notes/{ObjectId()}", json={"text": "hi"}, headers=h).status_code
        == 404
    )
    assert client.put("/api/library/notes/zzz", json={"text": "hi"}, headers=h).status_code == 400


def test_library_requires_login(make_client):
    client = make_client()
    assert client.get("/api/library/collections").status_code == 401
    assert client.get("/api/library/notes").status_code == 401
