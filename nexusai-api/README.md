# NexusAI API (FastAPI)

The Python backend for NexusAI, being built alongside the Express backend and taking over its
routes slice by slice. See [`../docs/API_CONTRACT.md`](../docs/API_CONTRACT.md) for what it must match.

## Run it

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows (use `source .venv/bin/activate` on macOS/Linux)
pip install -r requirements-dev.txt
copy .env.example .env             # then fill in MONGODB_URI and JWT_SECRET
uvicorn app.main:create_app --factory --reload --port 5000
```

Interactive docs are at `http://localhost:5000/api/docs` (switched off in production).

## Check it

```bash
ruff check . && ruff format --check .
pytest
```

## Layout

| Path | What it holds |
|---|---|
| `app/main.py` | `create_app()`: middleware, error handlers, routers, database lifespan |
| `app/config.py` | settings from environment variables (same names as the Express backend) |
| `app/errors.py` | error responses in the `{ "message" }` shape the React app expects |
| `app/middleware.py` | request ids, one log line per request, security headers, body limit, catch-all 500 |
| `app/logging.py` | structured logging (JSON in production) |
| `app/db.py` | MongoDB through PyMongo's async API |
| `app/auth.py` | login-token check (same tokens as Express) and the admin check |
| `app/ratelimit.py` | in-memory rate limits (general, AI, agent, and login/signup counting only failures) |
| `app/security.py`, `app/firebase.py`, `app/mailer.py` | bcrypt + JWT, Google sign-in token check, password-reset email |
| `app/services/news.py` | NewsAPI → Google RSS fallback, AI enrichment, upsert by title + region |
| `app/news_view.py` | `annotate`: article JSON with like/save counts and per-user flags |
| `app/indexes.py` | MongoDB indexes and TTLs the API relies on, created at start-up |
| `app/routers/` | `health`, `ai`, `agent` (plain + streaming), `quiz`, `auth`, `comments`, `library`, `news`, `admin` |
| `app/services/` | Groq client, translate, speech, the agent loop, its tools and model fallback |
| `app/schemas/` | request bodies and the agent's validated answer format |
| `tests/` | pytest suites; they use a fake database, so no MongoDB is needed |

## Design notes

- **The server stays up when MongoDB is down.** It logs `mongodb_unreachable`, `/api/health`
  returns `503`, and database routes return `503`, instead of crashing and restarting in a loop.
- **PyMongo async, not Motor.** Motor was deprecated in May 2025 in favour of PyMongo's async API.
- **Pure ASGI middleware**, so streaming responses (the agent's server-sent events) are never buffered.
- **Privacy:** user questions are sent to Groq to be answered, and article text to Google for
  translation and voice. Say so in any public description of the app.
