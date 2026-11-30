import httpx2
import pytest
from fastapi.testclient import TestClient

from app.auth import create_token
from app.config import Settings
from app.main import create_app


def _op_ok(value, cond: dict) -> bool:
    """One field's operator dict, e.g. {"$gte": x, "$lte": y}."""
    for op, arg in cond.items():
        if op == "$ne":
            if arg == value or (isinstance(value, list) and arg in value):
                return False
        elif op == "$in":
            options = list(arg)
            if isinstance(value, list):
                if not any(v in options for v in value):
                    return False
            elif value not in options:
                return False
        elif op in ("$gt", "$gte", "$lt", "$lte"):
            if value is None:
                return False
            if op == "$gt" and not value > arg:
                return False
            if op == "$gte" and not value >= arg:
                return False
            if op == "$lt" and not value < arg:
                return False
            if op == "$lte" and not value <= arg:
                return False
        elif op == "$exists":
            if (value is not None) != bool(arg):
                return False
        else:
            raise NotImplementedError(op)
    return True


def _matches(doc: dict, query: dict) -> bool:
    for key, cond in (query or {}).items():
        if key == "$text":
            words = cond["$search"].lower().split()
            haystack = " ".join(
                str(doc.get(f, "")) for f in ("title", "summary", "description")
            ).lower()
            if not any(w in haystack for w in words):
                return False
            doc["score"] = sum(haystack.count(w) for w in words)
        elif key == "$or":
            if not any(_matches(doc, sub) for sub in cond):
                return False
        elif isinstance(cond, dict) and cond and all(k.startswith("$") for k in cond):
            if not _op_ok(doc.get(key), cond):
                return False
        else:
            value = doc.get(key)
            if isinstance(value, list) and not isinstance(cond, list):
                if cond not in value:  # Mongo: an array field matches if any element does
                    return False
            elif value != cond:
                return False
    return True


class FakeCursor:
    def __init__(self, docs: list[dict]):
        self.docs = docs
        self.sort_args = None
        self.limit_n = None
        self.skip_n = 0

    def sort(self, key, direction=None):
        self.sort_args = (key, direction)
        keys = key if isinstance(key, list) else [(key, direction)]
        for name, order in reversed(keys):
            reverse = order == -1 or isinstance(order, dict)  # {"$meta": "textScore"} = best first
            self.docs.sort(key=lambda d, n=name: (d.get(n) is not None, d.get(n)), reverse=reverse)
        return self

    def skip(self, n):
        self.skip_n = n
        return self

    def limit(self, n):
        self.limit_n = n
        return self

    async def to_list(self, length=None):
        docs = self.docs[self.skip_n :]
        return docs[: self.limit_n or length]


class FakeCollection:
    def __init__(self, docs: list[dict], unique: list[tuple[str, ...]] | None = None):
        self.docs = docs
        self.unique = unique or []
        self.last_filter = None
        self.last_projection = None
        self.last_cursor: FakeCursor | None = None
        self.indexes: list = []

    def _check_unique(self, doc, ignore=None):
        from pymongo.errors import DuplicateKeyError

        for fields in self.unique:
            if any(doc.get(f) is None for f in fields):
                continue  # sparse-ish: documents missing the field never collide
            for other in self.docs:
                if other is ignore:
                    continue
                if all(other.get(f) == doc.get(f) for f in fields):
                    raise DuplicateKeyError(f"E11000 duplicate key {fields}")

    def find(self, query=None, projection=None):
        self.last_filter = query
        self.last_projection = projection
        matched = [dict(d) for d in self.docs if _matches(d, query)]
        self.last_cursor = FakeCursor(matched)
        return self.last_cursor

    async def find_one(self, query=None, projection=None):
        for d in self.docs:
            if _matches(d, query):
                return dict(d)
        return None

    async def count_documents(self, query=None):
        return sum(1 for d in self.docs if _matches(d, query))

    async def insert_one(self, doc):
        from bson import ObjectId

        doc = dict(doc)
        doc.setdefault("_id", ObjectId())
        self._check_unique(doc)
        self.docs.append(doc)
        return type("Inserted", (), {"inserted_id": doc["_id"]})()

    @staticmethod
    def _apply(doc, update, inserting=False):
        for field, value in update.get("$set", {}).items():
            doc[field] = value
        if inserting:
            for field, value in update.get("$setOnInsert", {}).items():
                doc[field] = value
        for field in update.get("$unset", {}):
            doc.pop(field, None)
        for field, value in update.get("$addToSet", {}).items():
            items = doc.setdefault(field, [])
            if value not in items:
                items.append(value)
        for field, value in update.get("$pull", {}).items():
            doc[field] = [i for i in doc.get(field, []) if i != value]

    def _update(self, query, update, upsert=False, many=False):
        hit = 0
        for d in self.docs:
            if _matches(d, query):
                trial = dict(d)
                self._apply(trial, update)
                self._check_unique(trial, ignore=d)
                self._apply(d, update)
                hit += 1
                if not many:
                    return d, hit
        if hit == 0 and upsert:
            from bson import ObjectId

            doc = {k: v for k, v in query.items() if not k.startswith("$")}
            doc["_id"] = ObjectId()
            self._apply(doc, update, inserting=True)
            self.docs.append(doc)
            return doc, 0
        return None, hit

    async def update_one(self, query, update, upsert=False):
        doc, hit = self._update(query, update, upsert)
        return type("Result", (), {"matched_count": hit})()

    async def update_many(self, query, update):
        _, hit = self._update(query, update, many=True)
        return type("Result", (), {"matched_count": hit, "modified_count": hit})()

    async def find_one_and_update(
        self, query, update, projection=None, return_document=None, upsert=False
    ):
        doc, _ = self._update(query, update, upsert)
        return dict(doc) if doc else None

    async def find_one_and_delete(self, query):
        for d in self.docs:
            if _matches(d, query):
                self.docs.remove(d)
                return dict(d)
        return None

    async def delete_one(self, query):
        for d in self.docs:
            if _matches(d, query):
                self.docs.remove(d)
                return type("Result", (), {"deleted_count": 1})()
        return type("Result", (), {"deleted_count": 0})()

    async def delete_many(self, query):
        keep = [d for d in self.docs if not _matches(d, query)]
        n = len(self.docs) - len(keep)
        self.docs[:] = keep
        return type("Result", (), {"deleted_count": n})()

    async def aggregate(self, pipeline):
        docs = [dict(d) for d in self.docs]
        for stage in pipeline:
            if "$match" in stage:
                docs = [d for d in docs if _matches(d, stage["$match"])]
            elif "$group" in stage:
                spec = stage["$group"]
                groups: dict = {}
                for d in docs:
                    key = d.get(spec["_id"].lstrip("$"))
                    groups.setdefault(key, {"_id": key, "count": 0})["count"] += 1
                docs = list(groups.values())
            elif "$sort" in stage:
                for name, order in reversed(list(stage["$sort"].items())):
                    docs.sort(key=lambda d, n=name: d.get(n), reverse=order == -1)
            elif "$limit" in stage:
                docs = docs[: stage["$limit"]]
            else:
                raise NotImplementedError(stage)
        return FakeCursor(docs)

    async def create_index(self, keys, **options):
        self.indexes.append((keys, options))


UNIQUE = {
    "users": [("email",), ("googleId",)],
    "collections": [("user", "name")],
    "notes": [("user", "article")],
}


class FakeDb:
    """Stands in for MongoDB: `command` for the health check, plus simple collections."""

    name = "fake"

    def __init__(self, healthy: bool = True, **collections: list[dict]):
        self.healthy = healthy
        self.collections = {name: FakeCollection(docs) for name, docs in collections.items()}
        for name, fields in UNIQUE.items():  # the unique indexes ensure_indexes() would create
            self[name].unique = fields

    async def command(self, name: str):
        if not self.healthy:
            raise ConnectionError("database is down")
        return {"ok": 1}

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection([]))


TEST_SECRET = "test-secret-test-secret-test-secret-1234"


def make_settings(**overrides) -> Settings:
    # _env_file=None so a developer's real .env never leaks into tests.
    values = {"app_env": "test", "jwt_secret": TEST_SECRET, "client_url": "http://localhost:5173"}
    values.update(overrides)
    return Settings(_env_file=None, **values)


def auth_header(secret: str = TEST_SECRET, user_id: str = "u1") -> dict[str, str]:
    return {"Authorization": f"Bearer {create_token(user_id, secret)}"}


def _no_outbound_calls(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f"unexpected outbound request to {request.url}")


@pytest.fixture
def anyio_backend():
    # Async tests run on asyncio (anyio's pytest plugin ships with FastAPI's dependencies).
    return "asyncio"


@pytest.fixture
def make_client():
    clients = []

    def _make(settings=None, db=None, *, routes=(), http_handler=None):
        http = httpx2.AsyncClient(
            transport=httpx2.MockTransport(http_handler or _no_outbound_calls)
        )
        app = create_app(settings or make_settings(), db or FakeDb(), http)
        for path, endpoint, methods in routes:
            app.add_api_route(path, endpoint, methods=methods)
        client = TestClient(app, raise_server_exceptions=False)
        client.__enter__()
        clients.append(client)
        return client

    yield _make
    for client in clients:
        client.__exit__(None, None, None)
