"""Bearer-token authentication, matching the Express `middleware/auth.js`.

Tokens are HS256 JWTs whose payload is `{"id": "<user id>"}`, signed with JWT_SECRET, so a
token issued by the Express backend works here and the other way round.
"""

import jwt
from fastapi import Request

from app.errors import ApiError
from app.security import sign_token
from app.util import to_object_id


async def current_user_id(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise ApiError(401, "Not authenticated")
    token = header.split(" ", 1)[1]
    secret = request.app.state.settings.jwt_secret
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"]) if secret else None
    except jwt.PyJWTError:
        payload = None
    user_id = payload.get("id") if isinstance(payload, dict) else None
    if not user_id:
        raise ApiError(401, "Invalid or expired token")
    request.state.user_id = str(user_id)
    return request.state.user_id


def create_token(user_id: str, secret: str, expires_in_seconds: int = 7 * 24 * 3600) -> str:
    """Sign a token the way the Express backend does (used by tests and the login routes)."""
    return sign_token(user_id, secret, str(expires_in_seconds))


async def require_admin(request: Request) -> None:
    """Must run after `current_user_id`. The role is read fresh from the database, not the token,
    so a revoked admin loses access immediately."""
    user_id = to_object_id(getattr(request.state, "user_id", ""))
    user = await request.app.state.db["users"].find_one({"_id": user_id}) if user_id else None
    if not user:
        raise ApiError(401, "Not authenticated")
    if user.get("role") != "admin":
        raise ApiError(403, "Admin access required")
