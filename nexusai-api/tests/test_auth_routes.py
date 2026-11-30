import hashlib
import re
from datetime import timedelta

import jwt
import pytest
from bson import ObjectId

from app import security
from app.ratelimit import auth_limiter
from app.util import utcnow
from tests.conftest import TEST_SECRET, FakeDb, make_settings
from tests.helpers import headers_for, make_article, make_user

GOOD = "Sup3rsecret"


@pytest.fixture(autouse=True)
def fast_bcrypt(monkeypatch):
    monkeypatch.setattr(security, "BCRYPT_ROUNDS", 4)  # cost 12 is ~250 ms a hash
    auth_limiter._hits.clear()
    yield
    auth_limiter._hits.clear()


def hashed(password: str) -> str:
    import bcrypt

    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(4)).decode()


def local_user(**fields):
    return make_user(password=hashed(GOOD), **fields)


# ---- signup / login -------------------------------------------------------------------------


def test_signup_creates_a_user_and_returns_a_working_token(make_client):
    db = FakeDb()
    client = make_client(db=db)
    r = client.post(
        "/api/auth/signup",
        json={"name": "  Asha Rao ", "email": " Asha@Example.COM ", "password": GOOD},
    )
    assert r.status_code == 201
    body = r.json()
    user = body["user"]
    assert user["email"] == "asha@example.com"
    assert user["name"] == "Asha Rao"
    assert (user["role"], user["authProvider"], user["onboarded"]) == ("user", "local", False)
    assert "password" not in user
    stored = db["users"].docs[0]
    assert stored["password"].startswith("$2") and stored["password"] != GOOD
    assert stored["__v"] == 0 and stored["createdAt"] == stored["updatedAt"]
    claims = jwt.decode(body["token"], TEST_SECRET, algorithms=["HS256"])
    assert claims["id"] == user["id"]
    assert client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {body['token']}"}
    ).is_success


def test_signup_rejects_a_taken_email(make_client):
    client = make_client(db=FakeDb(users=[local_user()]))
    r = client.post(
        "/api/auth/signup", json={"name": "Other", "email": "ASHA@example.com", "password": GOOD}
    )
    assert (r.status_code, r.json()) == (409, {"message": "Email already registered"})


def test_signup_reports_every_password_problem(make_client):
    r = make_client().post(
        "/api/auth/signup", json={"name": "Asha", "email": "a@b.co", "password": "abc"}
    )
    assert r.status_code == 400
    messages = [e["message"] for e in r.json()["errors"]]
    assert messages == [
        "Password must be at least 8 characters",
        "Password must contain an uppercase letter",
        "Password must contain a number",
    ]
    assert {e["field"] for e in r.json()["errors"]} == {"password"}


def test_signup_validates_name_and_email(make_client):
    r = make_client().post(
        "/api/auth/signup", json={"name": "A", "email": "nope", "password": GOOD}
    )
    fields = {e["field"]: e["message"] for e in r.json()["errors"]}
    assert fields == {
        "name": "Name must be at least 2 characters",
        "email": "Enter a valid email address",
    }


def test_login_succeeds_and_hides_the_hash(make_client):
    user = local_user(followedRegions=["india"])
    r = make_client(db=FakeDb(users=[user])).post(
        "/api/auth/login", json={"email": "Asha@example.com", "password": GOOD}
    )
    assert r.status_code == 200
    assert r.json()["user"]["followedRegions"] == ["india"]
    assert "password" not in r.json()["user"]


@pytest.mark.parametrize(
    "email,password", [("asha@example.com", "Wrong1234"), ("nobody@example.com", GOOD)]
)
def test_login_failures_share_one_message(make_client, email, password):
    r = make_client(db=FakeDb(users=[local_user()])).post(
        "/api/auth/login", json={"email": email, "password": password}
    )
    assert (r.status_code, r.json()) == (401, {"message": "Invalid email or password"})


def test_google_only_account_is_pointed_at_google(make_client):
    user = make_user(authProvider="google", googleId="g1")
    r = make_client(db=FakeDb(users=[user])).post(
        "/api/auth/login", json={"email": "asha@example.com", "password": GOOD}
    )
    assert r.status_code == 400
    assert "Continue with Google" in r.json()["message"]


def test_me_requires_a_token_and_a_live_user(make_client):
    client = make_client(db=FakeDb(users=[local_user()]))
    assert client.get("/api/auth/me").status_code == 401
    ghost = {"_id": ObjectId()}
    assert client.get("/api/auth/me", headers=headers_for(ghost)).status_code == 404


# ---- the failure-only limiter -----------------------------------------------------------------


def test_only_failed_logins_use_up_the_allowance(make_client):
    client = make_client(make_settings(app_env="development"), FakeDb(users=[local_user()]))
    good = {"email": "asha@example.com", "password": GOOD}
    bad = {"email": "asha@example.com", "password": "Wrong1234"}
    for _ in range(15):  # far past 10, but every one of them succeeded
        assert client.post("/api/auth/login", json=good).status_code == 200
    statuses = [client.post("/api/auth/login", json=bad).status_code for _ in range(11)]
    assert statuses == [401] * 10 + [429]
    blocked = client.post("/api/auth/login", json=good)
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


# ---- Google sign-in ---------------------------------------------------------------------------


class StubFirebase:
    def __init__(self, claims=None, error=None):
        self.claims, self.error = claims, error

    async def verify(self, token):
        if self.error:
            raise self.error
        return self.claims


def google_client(make_client, claims=None, error=None, users=()):
    db = FakeDb(users=list(users))
    client = make_client(db=db)
    client.app.state.firebase = StubFirebase(claims, error)
    return client, db


TOKEN = "x" * 30


def test_google_creates_a_new_account(make_client):
    client, db = google_client(
        make_client, {"uid": "g1", "email": "New@Example.com", "name": "New Person"}
    )
    r = client.post("/api/auth/google", json={"idToken": TOKEN})
    assert r.status_code == 200
    assert r.json()["user"]["email"] == "new@example.com"
    assert r.json()["user"]["authProvider"] == "google"
    assert db["users"].docs[0]["googleId"] == "g1"


def test_google_name_falls_back_to_the_email_prefix(make_client):
    client, _ = google_client(make_client, {"uid": "g1", "email": "kiran@example.com"})
    assert (
        client.post("/api/auth/google", json={"idToken": TOKEN}).json()["user"]["name"] == "kiran"
    )


def test_google_links_an_existing_password_account_once(make_client):
    user = local_user()
    client, db = google_client(
        make_client, {"uid": "g9", "email": "asha@example.com"}, users=[user]
    )
    r = client.post("/api/auth/google", json={"idToken": TOKEN})
    assert r.json()["user"]["id"] == str(user["_id"])
    assert len(db["users"].docs) == 1
    assert db["users"].docs[0]["googleId"] == "g9"
    assert db["users"].docs[0]["authProvider"] == "local"  # the password still works


def test_google_logs_in_by_google_id_even_if_the_email_changed(make_client):
    user = make_user(authProvider="google", googleId="g1", email="old@example.com")
    client, db = google_client(make_client, {"uid": "g1", "email": "new@example.com"}, users=[user])
    r = client.post("/api/auth/google", json={"idToken": TOKEN})
    assert r.json()["user"]["id"] == str(user["_id"])
    assert len(db["users"].docs) == 1


def test_google_rejections(make_client):
    from app.firebase import FirebaseNotConfigured, InvalidFirebaseToken

    client, _ = google_client(make_client, error=InvalidFirebaseToken("bad"))
    r = client.post("/api/auth/google", json={"idToken": TOKEN})
    assert (r.status_code, r.json()["message"]) == (401, "Invalid or expired Google sign-in token.")

    client, _ = google_client(make_client, error=FirebaseNotConfigured("off"))
    assert client.post("/api/auth/google", json={"idToken": TOKEN}).status_code == 503

    client, _ = google_client(make_client, {"uid": "g1"})
    assert client.post("/api/auth/google", json={"idToken": TOKEN}).status_code == 400

    assert client.post("/api/auth/google", json={"idToken": "short"}).status_code == 400


# ---- forgot / reset password ------------------------------------------------------------------


def test_forgot_password_stores_only_a_hash_and_emails_the_raw_token(make_client, monkeypatch):
    sent = []

    async def fake_send(settings, to, url):
        sent.append((to, url))
        return True

    monkeypatch.setattr("app.routers.auth.send_password_reset_email", fake_send)
    db = FakeDb(users=[local_user()])
    client = make_client(db=db)
    r = client.post("/api/auth/forgot-password", json={"email": "asha@example.com"})
    assert r.status_code == 200
    ((to, url),) = sent
    token = re.search(r"token=([0-9a-f]{64})$", url).group(1)
    assert url.startswith("http://localhost:5173/reset-password?token=")
    stored = db["users"].docs[0]
    assert stored["resetPasswordToken"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in stored.values()
    assert stored["resetPasswordExpires"] > utcnow() + timedelta(minutes=59)


def test_forgot_password_answers_the_same_for_unknown_and_google_accounts(make_client, monkeypatch):
    async def boom(*a):
        raise AssertionError("no email should be sent")

    monkeypatch.setattr("app.routers.auth.send_password_reset_email", boom)
    google = make_user(email="g@example.com", authProvider="google", googleId="g1")
    client = make_client(db=FakeDb(users=[google]))
    replies = [
        client.post("/api/auth/forgot-password", json={"email": e}).json()
        for e in ("nobody@example.com", "g@example.com")
    ]
    assert replies[0] == replies[1]


def test_a_failing_mail_server_does_not_leak_or_break(make_client, monkeypatch):
    async def broken(*a):
        raise OSError("smtp down")

    monkeypatch.setattr("app.routers.auth.send_password_reset_email", broken)
    client = make_client(db=FakeDb(users=[local_user()]))
    assert client.post("/api/auth/forgot-password", json={"email": "asha@example.com"}).is_success


def test_reset_password_flow(make_client):
    raw = "a" * 64
    user = local_user(
        resetPasswordToken=hashlib.sha256(raw.encode()).hexdigest(),
        resetPasswordExpires=utcnow() + timedelta(minutes=30),
        authProvider="google",
    )
    db = FakeDb(users=[user])
    client = make_client(db=db)
    r = client.post("/api/auth/reset-password", json={"token": raw, "password": "Brandnew1"})
    assert r.status_code == 200
    stored = db["users"].docs[0]
    assert "resetPasswordToken" not in stored and "resetPasswordExpires" not in stored
    assert stored["authProvider"] == "local"
    assert client.post(
        "/api/auth/login", json={"email": "asha@example.com", "password": "Brandnew1"}
    ).is_success
    again = client.post("/api/auth/reset-password", json={"token": raw, "password": "Another123"})
    assert again.status_code == 400


def test_reset_rejects_unknown_and_expired_tokens(make_client):
    raw = "b" * 64
    expired = local_user(
        resetPasswordToken=hashlib.sha256(raw.encode()).hexdigest(),
        resetPasswordExpires=utcnow() - timedelta(seconds=1),
    )
    client = make_client(db=FakeDb(users=[expired]))
    for token in (raw, "c" * 64):
        r = client.post("/api/auth/reset-password", json={"token": token, "password": "Brandnew1"})
        assert (r.status_code, r.json()["message"]) == (
            400,
            "This reset link is invalid or has expired.",
        )


# ---- followed regions, profile ------------------------------------------------------------------


def test_follow_and_unfollow_regions(make_client):
    user = local_user()
    client = make_client(db=FakeDb(users=[user]))
    h = headers_for(user)
    assert client.post("/api/auth/follow-region", json={"region": " India "}, headers=h).json() == {
        "followedRegions": ["india"]
    }
    again = client.post("/api/auth/follow-region", json={"region": "india"}, headers=h)
    assert again.json() == {"followedRegions": ["india"]}
    assert client.delete("/api/auth/follow-region/INDIA", headers=h).json() == {
        "followedRegions": []
    }


def test_follow_limit_is_six(make_client):
    user = local_user(followedRegions=["a1", "b2", "c3", "d4", "e5", "f6"])
    client = make_client(db=FakeDb(users=[user]))
    r = client.post("/api/auth/follow-region", json={"region": "g7"}, headers=headers_for(user))
    assert (r.status_code, r.json()["message"]) == (
        400,
        "You can follow up to 6 regions — unfollow one first.",
    )
    ok = client.post("/api/auth/follow-region", json={"region": "a1"}, headers=headers_for(user))
    assert ok.status_code == 200  # already followed: no error


def test_patch_me_updates_only_what_was_sent(make_client):
    user = local_user()
    db = FakeDb(users=[user])
    client = make_client(db=db)
    h = headers_for(user)
    r = client.patch(
        "/api/auth/me",
        json={"defaultRegion": " Japan ", "interests": ["ai", "space"], "onboarded": True},
        headers=h,
    )
    assert r.status_code == 200
    u = r.json()["user"]
    assert (u["defaultRegion"], u["interests"], u["onboarded"], u["name"]) == (
        "japan",
        ["ai", "space"],
        True,
        "Asha Rao",
    )
    assert client.patch("/api/auth/me", json={}, headers=h).status_code == 400
    assert client.patch("/api/auth/me", json={"onboarded": "yes"}, headers=h).status_code == 400
    assert client.patch("/api/auth/me", json={"interests": ["x"] * 9}, headers=h).status_code == 400


def test_change_password(make_client):
    user = local_user()
    client = make_client(db=FakeDb(users=[user]))
    h = headers_for(user)
    wrong = client.post(
        "/api/auth/change-password",
        json={"currentPassword": "Nope12345", "newPassword": "Brandnew1"},
        headers=h,
    )
    assert wrong.status_code == 401
    same = client.post(
        "/api/auth/change-password", json={"currentPassword": GOOD, "newPassword": GOOD}, headers=h
    )
    assert same.status_code == 400
    assert same.json()["errors"][0]["field"] == "newPassword"
    ok = client.post(
        "/api/auth/change-password",
        json={"currentPassword": GOOD, "newPassword": "Brandnew1"},
        headers=h,
    )
    assert ok.status_code == 200
    assert client.post(
        "/api/auth/login", json={"email": "asha@example.com", "password": "Brandnew1"}
    ).is_success


def test_change_password_on_a_google_account(make_client):
    user = make_user(authProvider="google", googleId="g1")
    r = make_client(db=FakeDb(users=[user])).post(
        "/api/auth/change-password",
        json={"currentPassword": "x", "newPassword": "Brandnew1"},
        headers=headers_for(user),
    )
    assert r.status_code == 400


# ---- delete account -----------------------------------------------------------------------------


def test_delete_account_removes_everything_it_owns(make_client):
    me, other = local_user(), make_user(email="other@example.com")
    article = make_article(likedBy=[me["_id"], other["_id"]], savedBy=[me["_id"]])
    db = FakeDb(
        users=[me, other],
        articles=[article],
        comments=[{"user": me["_id"]}, {"user": other["_id"]}],
        quizattempts=[{"user": me["_id"]}],
        agentruns=[{"user": me["_id"]}],
        readings=[{"user": me["_id"]}],
        collections=[{"user": me["_id"]}],
        notes=[{"user": me["_id"]}, {"user": other["_id"]}],
    )
    client = make_client(db=db)
    r = client.request(
        "DELETE",
        "/api/auth/me",
        json={"confirmEmail": "ASHA@example.com", "password": GOOD},
        headers=headers_for(me),
    )
    assert r.status_code == 200
    assert [u["_id"] for u in db["users"].docs] == [other["_id"]]
    for name in ("quizattempts", "agentruns", "readings", "collections"):
        assert db[name].docs == []
    assert [d["user"] for d in db["comments"].docs] == [other["_id"]]
    assert [d["user"] for d in db["notes"].docs] == [other["_id"]]
    assert db["articles"].docs[0]["likedBy"] == [other["_id"]]
    assert db["articles"].docs[0]["savedBy"] == []


def test_delete_account_needs_the_right_email_and_password(make_client):
    me = local_user()
    db = FakeDb(users=[me])
    client = make_client(db=db)
    h = headers_for(me)

    def delete(**body):
        return client.request("DELETE", "/api/auth/me", json=body, headers=h)

    assert delete(confirmEmail="wrong@example.com", password=GOOD).status_code == 400
    assert delete(confirmEmail="asha@example.com").status_code == 401
    assert delete(confirmEmail="asha@example.com", password="Nope12345").status_code == 401
    assert len(db["users"].docs) == 1


def test_google_account_deletes_with_just_the_email(make_client):
    me = make_user(authProvider="google", googleId="g1")
    db = FakeDb(users=[me])
    r = make_client(db=db).request(
        "DELETE", "/api/auth/me", json={"confirmEmail": "asha@example.com"}, headers=headers_for(me)
    )
    assert r.status_code == 200 and db["users"].docs == []
