import datetime as dt

import httpx2
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.firebase import (
    CERTS_URL,
    FirebaseNotConfigured,
    FirebaseVerifier,
    InvalidFirebaseToken,
)

pytestmark = pytest.mark.anyio

PROJECT = "nexus-demo"
NOW = 1_800_000_000.0


def make_key_and_cert():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(dt.datetime(2020, 1, 1))
        .not_valid_after(dt.datetime(2040, 1, 1))
        .sign(key, hashes.SHA256())
    )
    return key, cert.public_bytes(serialization.Encoding.PEM).decode()


KEY, CERT = make_key_and_cert()
OTHER_KEY, _ = make_key_and_cert()


def token(key=KEY, kid="k1", **overrides):
    claims = {
        "iss": f"https://securetoken.google.com/{PROJECT}",
        "aud": PROJECT,
        "sub": "uid-1",
        "iat": int(NOW) - 10,
        "exp": int(NOW) + 3000,
        "email": "a@example.com",
        **overrides,
    }
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


class Certs:
    """A fake Google certificates endpoint that counts how often it is asked."""

    def __init__(self, certs=None, max_age="max-age=600, public"):
        self.calls = 0
        self.certs = certs if certs is not None else {"k1": CERT}
        self.max_age = max_age

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == CERTS_URL
        self.calls += 1
        return httpx2.Response(200, json=self.certs, headers={"cache-control": self.max_age})


def verifier(handler, project=PROJECT, clock=None):
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return FirebaseVerifier(http, project, clock=clock or (lambda: NOW))


@pytest.fixture(autouse=True)
def freeze_time(monkeypatch):
    # PyJWT checks exp/iat against the real clock; pin it to NOW.
    monkeypatch.setattr("jwt.api_jwt.datetime", _FrozenDatetime)


class _FrozenDatetime(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return dt.datetime.fromtimestamp(NOW, tz)


async def test_valid_token_returns_claims_with_uid():
    claims = await verifier(Certs()).verify(token())
    assert claims["uid"] == "uid-1" and claims["email"] == "a@example.com"


async def test_certificates_are_cached_until_max_age():
    certs, now = Certs(), [NOW]
    v = verifier(certs, clock=lambda: now[0])
    await v.verify(token())
    await v.verify(token())
    assert certs.calls == 1
    now[0] = NOW + 601
    await v.verify(token(exp=int(NOW) + 5000))
    assert certs.calls == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"key": OTHER_KEY},  # signed by someone else
        {"aud": "another-project"},
        {"iss": "https://securetoken.google.com/another-project"},
        {"exp": 1_700_000_000},  # long expired
        {"sub": None},  # required claim missing
        {"sub": "x" * 129},
        {"kid": "unknown"},
    ],
)
async def test_bad_tokens_are_rejected(bad):
    with pytest.raises(InvalidFirebaseToken):
        await verifier(Certs()).verify(token(**bad))


async def test_garbage_and_wrong_algorithm_are_rejected():
    v = verifier(Certs())
    with pytest.raises(InvalidFirebaseToken):
        await v.verify("not-a-jwt")
    hs = jwt.encode({"sub": "x"}, "k" * 40, algorithm="HS256", headers={"kid": "k1"})
    with pytest.raises(InvalidFirebaseToken):
        await v.verify(hs)


async def test_unreachable_certificate_endpoint_is_an_invalid_token():
    def down(request):
        raise httpx2.ConnectError("offline")

    with pytest.raises(InvalidFirebaseToken):
        await verifier(down).verify(token())


async def test_missing_project_id_is_not_configured():
    with pytest.raises(FirebaseNotConfigured):
        await verifier(Certs(), project="").verify(token())
