import pytest

from app import mailer
from app.indexes import INDEXES, ensure_indexes
from tests.conftest import FakeDb, make_settings

pytestmark = pytest.mark.anyio

URL = "http://localhost:5173/reset-password?token=abc"


def test_reset_email_has_the_link_in_both_parts():
    message = mailer.build_reset_email(make_settings(smtp_user="me@x.io"), "you@x.io", URL)
    assert (message["To"], message["From"]) == ("you@x.io", "me@x.io")
    assert message["Subject"] == "Reset your NexusAI password"
    text, html = (p.get_content() for p in message.iter_parts())
    assert URL in text and f'href="{URL}"' in html


async def test_unconfigured_smtp_sends_nothing():
    assert await mailer.send_password_reset_email(make_settings(), "you@x.io", URL) is False


async def test_configured_smtp_hands_the_message_to_the_sender(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "_send", lambda settings, message: sent.append(message))
    settings = make_settings(smtp_host="h", smtp_user="u", smtp_pass="p")
    assert await mailer.send_password_reset_email(settings, "you@x.io", URL) is True
    assert sent[0]["To"] == "you@x.io"


async def test_ensure_indexes_creates_every_collection_and_survives_failures():
    db = FakeDb()
    await ensure_indexes(db)
    assert set(db.collections) >= set(INDEXES)
    assert {"users", "articles", "comments", "collections", "notes", "readings"} <= set(INDEXES)

    broken = FakeDb()

    def explode(name):
        raise RuntimeError("down")

    broken.__class__ = type("Broken", (FakeDb,), {"__getitem__": lambda self, n: explode(n)})
    await ensure_indexes(broken)  # logs, does not raise


async def test_index_definitions_match_the_mongoose_ones():
    by_key = {
        (name, tuple(k for k, _ in keys)): opts
        for name, defs in INDEXES.items()
        for keys, opts in defs
    }
    assert by_key[("users", ("email",))] == {"unique": True}
    assert by_key[("users", ("googleId",))] == {"unique": True, "sparse": True}
    assert by_key[("articles", ("title", "region"))] == {"unique": True}
    assert by_key[("articles", ("fetchedAt",))] == {"expireAfterSeconds": 30 * 86400}
    assert by_key[("readings", ("readAt",))] == {"expireAfterSeconds": 90 * 86400}
    text = by_key[("articles", ("title", "summary", "description"))]
    assert text == {
        "weights": {"title": 5, "summary": 3, "description": 1},
        "name": "ArticleTextIndex",
    }
    assert len([1 for k in by_key if k[0] == "articles"]) == 7
