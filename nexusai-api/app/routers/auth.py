"""/api/auth: signup, login, Google sign-in, password reset, profile, followed regions, delete."""

import hashlib
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.auth import current_user_id
from app.deps import Db
from app.errors import ApiError
from app.firebase import FirebaseNotConfigured, InvalidFirebaseToken
from app.logging import get_logger
from app.mailer import send_password_reset_email
from app.ratelimit import auth_limiter, succeeded
from app.schemas.auth import (
    ChangePasswordBody,
    DeleteAccountBody,
    FollowRegionBody,
    ForgotPasswordBody,
    GoogleAuthBody,
    LoginBody,
    ResetPasswordBody,
    SignupBody,
    UpdateMeBody,
)
from app.security import hash_password, sign_token, verify_password
from app.util import to_object_id, utcnow

log = get_logger("nexusai.auth")

router = APIRouter(prefix="/auth", tags=["auth"])

MAX_FOLLOWED_REGIONS = 6
RESET_TOKEN_LIFETIME = timedelta(hours=1)
MAX_FOLLOWED_MESSAGE = "You can follow up to 6 regions — unfollow one first."


def public_user(user: dict) -> dict:
    """What the browser may know about a user: never the password hash or reset token."""
    return {
        "id": str(user["_id"]),
        "name": user.get("name"),
        "email": user.get("email"),
        "role": user.get("role"),
        "authProvider": user.get("authProvider"),
        "followedRegions": user.get("followedRegions") or [],
        "defaultRegion": user.get("defaultRegion") or "",
        "interests": user.get("interests") or [],
        "onboarded": bool(user.get("onboarded")),
    }


def new_user(**fields) -> dict:
    """A user document with the defaults the Mongoose schema used to fill in."""
    now = utcnow()
    return {
        "role": "user",
        "authProvider": "local",
        "followedRegions": [],
        "defaultRegion": "",
        "interests": [],
        "onboarded": False,
        **fields,
        "createdAt": now,
        "updatedAt": now,
        "__v": 0,
    }


def _token(request: Request, user_id) -> str:
    settings = request.app.state.settings
    return sign_token(str(user_id), settings.jwt_secret, settings.jwt_expires_in)


async def _load_user(db, user_id: str) -> dict:
    oid = to_object_id(user_id)
    user = await db["users"].find_one({"_id": oid}) if oid else None
    if not user:
        raise ApiError(404, "User not found")
    return user


@router.post("/signup", status_code=201, dependencies=[Depends(auth_limiter)])
async def signup(body: SignupBody, request: Request, db: Db):
    if await db["users"].find_one({"email": body.email}):
        raise ApiError(409, "Email already registered")
    user = new_user(
        name=body.name,
        email=body.email,
        password=await hash_password(body.password),
        authProvider="local",
    )
    try:
        user["_id"] = (await db["users"].insert_one(user)).inserted_id
    except DuplicateKeyError as exc:  # two signups raced past the check above
        raise ApiError(409, "Email already registered") from exc
    succeeded(request)
    return {"token": _token(request, user["_id"]), "user": public_user(user)}


@router.post("/login", dependencies=[Depends(auth_limiter)])
async def login(body: LoginBody, request: Request, db: Db):
    user = await db["users"].find_one({"email": body.email})
    if not user:
        raise ApiError(401, "Invalid email or password")
    if user.get("authProvider") == "google" and not user.get("password"):
        raise ApiError(400, 'This account uses Google sign-in. Use "Continue with Google" instead.')
    if not await verify_password(body.password, user.get("password")):
        raise ApiError(401, "Invalid email or password")
    succeeded(request)
    return {"token": _token(request, user["_id"]), "user": public_user(user)}


@router.get("/me")
async def get_me(db: Db, user_id: str = Depends(current_user_id)):
    return {"user": public_user(await _load_user(db, user_id))}


@router.post("/google", dependencies=[Depends(auth_limiter)])
async def google_auth(body: GoogleAuthBody, request: Request, db: Db):
    """Verifies a Firebase ID token from the app's Google sign-in popup, then logs into the
    matching account or creates one. Our own token is issued afterwards, so the rest of the API
    never needs to know Firebase was involved."""
    try:
        decoded = await request.app.state.firebase.verify(body.idToken)
    except FirebaseNotConfigured as exc:
        raise ApiError(503, "Google sign-in is not set up on this server yet.") from exc
    except InvalidFirebaseToken as exc:
        log.warning("google_token_rejected", reason=str(exc))
        raise ApiError(401, "Invalid or expired Google sign-in token.") from exc

    uid, email = decoded["uid"], decoded.get("email")
    if not email:
        raise ApiError(400, "Your Google account has no email address.")
    email = email.lower()

    user = await db["users"].find_one({"$or": [{"googleId": uid}, {"email": email}]})
    if not user:
        user = new_user(
            name=decoded.get("name") or email.split("@")[0],
            email=email,
            authProvider="google",
            googleId=uid,
        )
        user["_id"] = (await db["users"].insert_one(user)).inserted_id
    elif not user.get("googleId"):
        # An existing email/password account with the same email: link it to this Google
        # identity instead of creating a duplicate.
        user["googleId"] = uid
        await db["users"].update_one(
            {"_id": user["_id"]}, {"$set": {"googleId": uid, "updatedAt": utcnow()}}
        )
    succeeded(request)
    return {"token": _token(request, user["_id"]), "user": public_user(user)}


@router.post("/forgot-password", dependencies=[Depends(auth_limiter)])
async def forgot_password(body: ForgotPasswordBody, request: Request, db: Db):
    user = await db["users"].find_one({"email": body.email})
    # Only local accounts have a password to reset. The reply is identical either way, so it
    # cannot be used to find out which emails are registered.
    if user and user.get("authProvider") == "local":
        raw_token = secrets.token_hex(32)
        await db["users"].update_one(
            {"_id": user["_id"]},
            {
                "$set": {
                    # Only the hash is stored: the raw token exists in the email alone.
                    "resetPasswordToken": hashlib.sha256(raw_token.encode()).hexdigest(),
                    "resetPasswordExpires": utcnow() + RESET_TOKEN_LIFETIME,
                    "updatedAt": utcnow(),
                }
            },
        )
        reset_url = f"{request.app.state.settings.client_url}/reset-password?token={raw_token}"
        try:
            await send_password_reset_email(request.app.state.settings, user["email"], reset_url)
        except Exception:
            log.error("password_reset_email_failed", exc_info=True)
    succeeded(request)
    return {"message": "If that email is registered, a password reset link has been sent."}


@router.post("/reset-password", dependencies=[Depends(auth_limiter)])
async def reset_password(body: ResetPasswordBody, request: Request, db: Db):
    hashed = hashlib.sha256(body.token.encode()).hexdigest()
    user = await db["users"].find_one(
        {"resetPasswordToken": hashed, "resetPasswordExpires": {"$gt": utcnow()}}
    )
    if not user:
        raise ApiError(400, "This reset link is invalid or has expired.")
    await db["users"].update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "password": await hash_password(body.password),
                "authProvider": "local",  # in case this was a Google-only account
                "updatedAt": utcnow(),
            },
            "$unset": {"resetPasswordToken": "", "resetPasswordExpires": ""},
        },
    )
    succeeded(request)
    return {"message": "Password has been reset. You can now log in."}


@router.post("/follow-region")
async def follow_region(body: FollowRegionBody, db: Db, user_id: str = Depends(current_user_id)):
    region = body.region.lower()
    user = await _load_user(db, user_id)
    followed = user.get("followedRegions") or []
    if region not in followed:
        if len(followed) >= MAX_FOLLOWED_REGIONS:
            raise ApiError(400, MAX_FOLLOWED_MESSAGE)
        await db["users"].update_one(
            {"_id": user["_id"]},
            {"$addToSet": {"followedRegions": region}, "$set": {"updatedAt": utcnow()}},
        )
        followed = [*followed, region]
    return {"followedRegions": followed}


@router.delete("/follow-region/{region}")
async def unfollow_region(region: str, db: Db, user_id: str = Depends(current_user_id)):
    user = await db["users"].find_one_and_update(
        {"_id": to_object_id(user_id)},
        {"$pull": {"followedRegions": region.lower()}, "$set": {"updatedAt": utcnow()}},
        return_document=ReturnDocument.AFTER,
    )
    if not user:
        raise ApiError(404, "User not found")
    return {"followedRegions": user.get("followedRegions") or []}


@router.patch("/me")
async def update_me(body: UpdateMeBody, db: Db, user_id: str = Depends(current_user_id)):
    changes = {f: getattr(body, f) for f in body.model_fields_set if getattr(body, f) is not None}
    user = await db["users"].find_one_and_update(
        {"_id": to_object_id(user_id)},
        {"$set": {**changes, "updatedAt": utcnow()}},
        return_document=ReturnDocument.AFTER,
    )
    if not user:
        raise ApiError(404, "User not found")
    return {"user": public_user(user)}


@router.post("/change-password", dependencies=[Depends(current_user_id), Depends(auth_limiter)])
async def change_password(
    body: ChangePasswordBody, request: Request, db: Db, user_id: str = Depends(current_user_id)
):
    user = await _load_user(db, user_id)
    if not user.get("password"):
        raise ApiError(400, "This account signs in with Google, so it has no password to change.")
    if not await verify_password(body.currentPassword, user["password"]):
        raise ApiError(401, "Your current password is incorrect.")
    await db["users"].update_one(
        {"_id": user["_id"]},
        {"$set": {"password": await hash_password(body.newPassword), "updatedAt": utcnow()}},
    )
    succeeded(request)
    return {"message": "Password updated."}


@router.delete("/me", dependencies=[Depends(current_user_id), Depends(auth_limiter)])
async def delete_me(
    body: DeleteAccountBody, request: Request, db: Db, user_id: str = Depends(current_user_id)
):
    """Removes the account and everything tied to it. The user must retype their email, and
    local accounts must also give their password, so a stolen token alone cannot wipe an account."""
    user = await _load_user(db, user_id)
    if body.confirmEmail != user["email"]:
        raise ApiError(400, "That email does not match your account.")
    if user.get("password") and not (
        body.password and await verify_password(body.password, user["password"])
    ):
        raise ApiError(401, "Your password is incorrect.")

    uid = user["_id"]
    await db["articles"].update_many({}, {"$pull": {"likedBy": uid, "savedBy": uid}})
    for collection in (
        "comments",
        "quizattempts",
        "agentruns",
        "readings",
        "collections",
        "notes",
    ):
        await db[collection].delete_many({"user": uid})
    await db["users"].delete_one({"_id": uid})
    succeeded(request)
    return {"message": "Your account and its data have been deleted."}
