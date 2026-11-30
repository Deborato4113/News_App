"""Verifies the Firebase ID token the React app gets from Google sign-in.

Done by hand (PyJWT + Google's public certificates) instead of the heavy firebase-admin package:
an ID token is an RS256 JWT, and Firebase documents exactly what to check.
https://firebase.google.com/docs/auth/admin/verify-id-tokens
"""

import time

import httpx2
import jwt
from cryptography import x509

CERTS_URL = (
    "https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
)


class FirebaseNotConfigured(Exception):
    pass


class InvalidFirebaseToken(Exception):
    pass


class FirebaseVerifier:
    def __init__(self, http: httpx2.AsyncClient, project_id: str, clock=time.time):
        self._http = http
        self._project_id = project_id
        self._clock = clock
        self._keys: dict[str, object] = {}
        self._keys_expire = 0.0

    async def _public_keys(self) -> dict[str, object]:
        # Google rotates these keys; the Cache-Control header says how long a copy stays valid.
        if self._keys and self._clock() < self._keys_expire:
            return self._keys
        try:
            response = await self._http.get(CERTS_URL)
            response.raise_for_status()
            certs = response.json()
        except (httpx2.HTTPError, ValueError) as exc:
            raise InvalidFirebaseToken("could not fetch Google's signing keys") from exc
        self._keys = {
            kid: x509.load_pem_x509_certificate(pem.encode()).public_key()
            for kid, pem in certs.items()
        }
        max_age = 3600
        for part in response.headers.get("cache-control", "").split(","):
            if part.strip().startswith("max-age="):
                max_age = int(part.strip().removeprefix("max-age=") or max_age)
        self._keys_expire = self._clock() + max_age
        return self._keys

    async def verify(self, id_token: str) -> dict:
        """Return the token's claims (uid, email, name, ...) or raise InvalidFirebaseToken."""
        if not self._project_id:
            raise FirebaseNotConfigured("Firebase is not configured")
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise InvalidFirebaseToken("malformed token") from exc
        if header.get("alg") != "RS256":
            raise InvalidFirebaseToken("wrong algorithm")
        key = (await self._public_keys()).get(header.get("kid"))
        if key is None:
            raise InvalidFirebaseToken("unknown signing key")
        try:
            claims = jwt.decode(
                id_token,
                key,  # type: ignore[arg-type]
                algorithms=["RS256"],
                audience=self._project_id,
                issuer=f"https://securetoken.google.com/{self._project_id}",
                options={"require": ["exp", "iat", "aud", "iss", "sub"]},
                leeway=10,
            )
        except jwt.PyJWTError as exc:
            raise InvalidFirebaseToken(str(exc)) from exc
        if not claims.get("sub") or len(claims["sub"]) > 128:
            raise InvalidFirebaseToken("bad subject")
        claims["uid"] = claims["sub"]
        return claims
