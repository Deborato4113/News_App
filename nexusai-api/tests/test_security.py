import jwt
import pytest

from app import security
from app.security import hash_password, parse_duration, sign_token, verify_password
from tests.conftest import TEST_SECRET

pytestmark = pytest.mark.anyio

# Hashes made by the Express backend's bcryptjs 2.4.3 (cost 12 and 10).
BCRYPTJS_HASH = "$2a$12$f3FtjTi23zOkVXwMqtXiz.BQfB4a.cPtdPVNn7Jg0FlaHNVhVSklu"
BCRYPTJS_LONG_HASH = "$2a$10$enr/5NGkMgDZfYSAeBlQduMXdmYECks9jxMEs7L31/71yhtYNejyy"


async def test_verifies_a_hash_made_by_bcryptjs():
    assert await verify_password("Passw0rd!x", BCRYPTJS_HASH) is True
    assert await verify_password("Passw0rd!y", BCRYPTJS_HASH) is False


async def test_password_longer_than_72_bytes_is_cut_like_bcryptjs():
    # 40 two-byte characters + "tail" is 84 bytes; only the first 72 count, on both sides.
    assert await verify_password("é" * 40 + "tail", BCRYPTJS_LONG_HASH) is True
    assert await verify_password("é" * 40 + "other", BCRYPTJS_LONG_HASH) is True
    assert await verify_password("é" * 35, BCRYPTJS_LONG_HASH) is False


async def test_hash_round_trip_and_cost(monkeypatch):
    hashed = await hash_password("Round-Trip1")
    assert hashed.startswith("$2b$12$")
    assert await verify_password("Round-Trip1", hashed) is True
    assert await verify_password("round-trip1", hashed) is False
    assert security.BCRYPT_ROUNDS == 12


async def test_missing_or_invalid_hash_never_verifies():
    assert await verify_password("x", None) is False
    assert await verify_password("x", "not-a-hash") is False


def test_parse_duration():
    assert parse_duration("7d") == 7 * 86400
    assert parse_duration("15m") == 900
    assert parse_duration("3600") == 3600
    assert parse_duration("garbage") == 7 * 86400


def test_sign_token_matches_the_express_shape():
    claims = jwt.decode(sign_token("abc123", TEST_SECRET, "1h"), TEST_SECRET, algorithms=["HS256"])
    assert claims["id"] == "abc123"
    assert claims["exp"] - claims["iat"] == 3600
