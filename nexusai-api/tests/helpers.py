"""Builders shared by the Phase 3 route tests."""

from datetime import UTC, datetime

from bson import ObjectId

from tests.conftest import auth_header

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def make_user(**fields) -> dict:
    return {
        "_id": ObjectId(),
        "name": "Asha Rao",
        "email": "asha@example.com",
        "role": "user",
        "authProvider": "local",
        "followedRegions": [],
        "defaultRegion": "",
        "interests": [],
        "onboarded": False,
        "createdAt": NOW,
        "updatedAt": NOW,
        **fields,
    }


def make_article(**fields) -> dict:
    return {
        "_id": ObjectId(),
        "title": "Chips rally",
        "region": "india",
        "category": "technology",
        "fetchedAt": NOW,
        "likedBy": [],
        "savedBy": [],
        **fields,
    }


def headers_for(user: dict) -> dict[str, str]:
    return auth_header(user_id=str(user["_id"]))
