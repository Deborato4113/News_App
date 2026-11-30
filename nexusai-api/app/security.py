"""Password hashing and login tokens, compatible with the Express backend (bcryptjs, JWT)."""

import asyncio
import re
import time

import bcrypt
import jwt

BCRYPT_ROUNDS = 12  # same cost as the Express backend
_BCRYPT_MAX_BYTES = 72  # bcrypt only reads the first 72 bytes; bcryptjs ignores the rest silently


def _prepare(password: str) -> bytes:
    # Newer bcrypt releases raise on longer passwords instead of truncating like bcryptjs does,
    # so cut it the same way to keep every existing hash verifiable.
    return password.encode("utf-8")[:_BCRYPT_MAX_BYTES]


async def hash_password(password: str) -> str:
    # bcrypt takes ~250 ms of CPU by design: run it off the event loop so requests keep moving.
    return await asyncio.to_thread(
        lambda: bcrypt.hashpw(_prepare(password), bcrypt.gensalt(BCRYPT_ROUNDS)).decode()
    )


async def verify_password(password: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return await asyncio.to_thread(bcrypt.checkpw, _prepare(password), hashed.encode())
    except ValueError:  # not a valid bcrypt hash
        return False


_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(value: str, default: int = 7 * 86400) -> int:
    """'7d' -> 604800 seconds. Accepts what jsonwebtoken's expiresIn accepts: a bare number of
    seconds, or a number plus s/m/h/d/w."""
    match = re.fullmatch(r"\s*(\d+)\s*([smhdw]?)\s*", value or "")
    if not match:
        return default
    return int(match.group(1)) * _UNITS.get(match.group(2) or "s", 1)


def sign_token(user_id: str, secret: str, expires_in: str = "7d") -> str:
    now = int(time.time())
    return jwt.encode(
        {"id": user_id, "iat": now, "exp": now + parse_duration(expires_in)}, secret, "HS256"
    )
