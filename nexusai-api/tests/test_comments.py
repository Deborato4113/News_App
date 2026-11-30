from bson import ObjectId

from tests.conftest import FakeDb
from tests.helpers import NOW, headers_for, make_article, make_user


def setup():
    me = make_user()
    other = make_user(name="Ravi", email="ravi@example.com")
    admin = make_user(name="Boss", email="boss@example.com", role="admin")
    article = make_article()
    return me, other, admin, article


def comment(article, user, text, minute=0):
    from datetime import timedelta

    at = NOW + timedelta(minutes=minute)
    return {
        "_id": ObjectId(),
        "article": article["_id"],
        "user": user["_id"],
        "text": text,
        "createdAt": at,
        "updatedAt": at,
    }


def test_requires_login(make_client):
    r = make_client().get(f"/api/news/{ObjectId()}/comments")
    assert r.status_code == 401


def test_list_is_newest_first_with_names_and_a_deleted_user_fallback(make_client):
    me, other, _, article = setup()
    gone = {"_id": ObjectId()}
    db = FakeDb(
        users=[me, other],
        comments=[
            comment(article, me, "first", 1),
            comment(article, gone, "orphan", 2),
            comment(article, other, "third", 3),
            comment(make_article(), me, "elsewhere", 4),
        ],
    )
    r = make_client(db=db).get(f"/api/news/{article['_id']}/comments", headers=headers_for(me))
    body = r.json()
    assert body["count"] == 3
    assert [c["text"] for c in body["comments"]] == ["third", "orphan", "first"]
    assert body["comments"][0]["user"] == {"id": str(other["_id"]), "name": "Ravi"}
    assert body["comments"][1]["user"] == {"name": "Deleted user"}
    assert body["comments"][2]["createdAt"].endswith("Z")


def test_invalid_ids_are_400(make_client):
    me = make_user()
    client = make_client(db=FakeDb(users=[me]))
    h = headers_for(me)
    assert client.get("/api/news/zzz/comments", headers=h).json() == {
        "message": "Invalid article id"
    }
    assert client.post("/api/news/zzz/comments", json={"text": "hi"}, headers=h).status_code == 400
    assert client.delete("/api/news/comments/zzz", headers=h).json() == {
        "message": "Invalid comment id"
    }


def test_add_comment(make_client):
    me, _, _, article = setup()
    db = FakeDb(users=[me], articles=[article])
    r = make_client(db=db).post(
        f"/api/news/{article['_id']}/comments",
        json={"text": "  Great read  "},
        headers=headers_for(me),
    )
    assert r.status_code == 201
    body = r.json()
    assert body["text"] == "Great read"
    assert body["user"] == {"id": str(me["_id"]), "name": "Asha Rao"}
    stored = db["comments"].docs[0]
    assert stored["article"] == article["_id"] and stored["__v"] == 0


def test_add_comment_rules(make_client):
    me, _, _, article = setup()
    client = make_client(db=FakeDb(users=[me], articles=[article]))
    h = headers_for(me)
    url = f"/api/news/{article['_id']}/comments"
    assert client.post(url, json={"text": "   "}, headers=h).status_code == 400
    assert client.post(url, json={"text": "x" * 501}, headers=h).status_code == 400
    assert client.post(
        f"/api/news/{ObjectId()}/comments", json={"text": "hi"}, headers=h
    ).json() == {"message": "Article not found"}
    ghost = {"_id": ObjectId()}
    assert client.post(url, json={"text": "hi"}, headers=headers_for(ghost)).json() == {
        "message": "User not found"
    }


def test_owner_and_admin_can_delete_others_cannot(make_client):
    me, other, admin, article = setup()
    mine = comment(article, me, "mine")
    db = FakeDb(users=[me, other, admin], articles=[article], comments=[mine])
    client = make_client(db=db)
    url = f"/api/news/comments/{mine['_id']}"

    r = client.delete(url, headers=headers_for(other))
    assert (r.status_code, r.json()["message"]) == (403, "Not allowed to delete this comment")
    assert len(db["comments"].docs) == 1

    assert client.delete(url, headers=headers_for(admin)).json() == {"message": "Comment deleted"}
    assert db["comments"].docs == []
    assert client.delete(url, headers=headers_for(me)).status_code == 404

    again = comment(article, me, "again")
    db["comments"].docs.append(again)
    assert client.delete(f"/api/news/comments/{again['_id']}", headers=headers_for(me)).is_success


def test_deleted_users_token_cannot_delete_someone_elses_comment(make_client):
    me, _, _, article = setup()
    mine = comment(article, me, "mine")
    db = FakeDb(users=[me], comments=[mine])
    r = make_client(db=db).delete(
        f"/api/news/comments/{mine['_id']}", headers=headers_for({"_id": ObjectId()})
    )
    assert r.status_code == 403
