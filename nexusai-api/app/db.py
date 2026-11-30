"""MongoDB access through PyMongo's async API (the replacement for the deprecated Motor)."""

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from app.config import Settings


def create_client(settings: Settings) -> AsyncMongoClient:
    # The client connects lazily. A short selection timeout means a dead database gives a
    # quick 503 instead of a request that hangs for the 30 s default.
    return AsyncMongoClient(
        settings.mongodb_uri,
        serverSelectionTimeoutMS=5000,
        appname="nexusai-api",
    )


def default_database(client: AsyncMongoClient, settings: Settings) -> AsyncDatabase:
    return client.get_default_database(default=settings.mongodb_default_db)
