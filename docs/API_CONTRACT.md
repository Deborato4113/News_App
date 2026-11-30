# NexusAI API contract

What the Express backend (`nexusai-news-backend`) does today, and what the FastAPI service
(`nexusai-api`) must keep doing, so the React app works against either one without changes.
The existing supertest suites in `nexusai-news-backend/tests/api/` are the executable version of
this contract; each one is ported to pytest as its slice is migrated.

## Global behaviour

| Rule | Express today | FastAPI |
|---|---|---|
| Error body | `{ "message": "..." }` | same (`app/errors.py`) |
| Validation error | `400 { "message": "Validation failed", "errors": [{ "field", "message" }] }` | same |
| Unknown `/api/*` route | `404 { "message": "Not found" }` | same |
| Body size limit | 100 kb | 100 kb, `413` (`BodyLimitMiddleware`) |
| CORS | one origin, `CLIENT_URL` | same |
| Security headers | `helmet()` | same set (`SECURITY_HEADERS`) |
| 5xx in production | generic `"Internal server error"` | same |
| Auth | `Authorization: Bearer <JWT>`; `401 "Not authenticated"` / `401 "Invalid or expired token"` | same |
| Admin | role read fresh from the database; `403 "Admin access required"` | same |
| JWT | HS256, payload `{ id }`, `JWT_SECRET`, expiry `JWT_EXPIRES_IN` (default `7d`) | same, so existing tokens stay valid |
| Passwords | bcrypt hashes (`$2…`) in `users.password`, never selected by default | `bcrypt` package reads the same hashes |
| Health | `GET /api/health` → `{ status, db, time }`, `503` when the database is down | same; the process also stays up when the database is down |

## Rate limits (per window)

| Limiter | Limit | Applied to |
|---|---|---|
| general | 300 / 15 min per IP | every `/api/*` request |
| auth | 10 / 15 min per IP, failed requests only | signup, login, google, forgot/reset password, change-password, delete account |
| ai | 20 / 5 min per IP | `/api/ai/*` |
| agent | 8 / 10 min **per user** | `/api/agent/ask`, `/api/agent/ask/stream` |

## Routes

`auth` = needs a valid JWT. Routes are matched top to bottom, so static paths come before `/:id`.

### `/api/auth`
| Method + path | Needs | Body |
|---|---|---|
| `POST /signup` | auth limiter | `name` 2–80, `email`, `password` (8–128, lower + upper + digit) |
| `POST /login` | auth limiter | `email`, `password` |
| `POST /google` | auth limiter | `idToken` (Firebase ID token, ≥ 20 chars) |
| `POST /forgot-password` | auth limiter | `email` |
| `POST /reset-password` | auth limiter | `token`, `password` |
| `GET /me` | auth | |
| `PATCH /me` | auth | any of `name`, `defaultRegion`, `interests` (≤ 8), `onboarded`; at least one |
| `DELETE /me` | auth, auth limiter | `confirmEmail`, `password` (local accounts) |
| `POST /change-password` | auth, auth limiter | `currentPassword`, `newPassword` (must differ) |
| `POST /follow-region` | auth | `region` |
| `DELETE /follow-region/:region` | auth | |

### `/api/news` (all need auth)
`GET /` · `POST /refresh` (`region` default `mumbai`, `limit` 1–50 default 12) · `GET /search` ·
`GET /trending` · `GET /saved` · `GET /read-ids` · `GET /history` · `GET /:id/comments` ·
`POST /:id/comments` (`text` 1–500) · `DELETE /comments/:commentId` · `POST /:id/like` ·
`POST /:id/save` · `POST /:id/read` · `GET /:id`

### `/api/ai` (auth + ai limiter)
`POST /ask` (`question` 3–500, `region`) · `POST /quiz` (`region`, `count` 1–10 default 5) ·
`POST /summarize` (`text` 20–8000) · `POST /translate` (`text` 3–4000, `targetLang` from the
language list; Google Translate first, Groq as the backup; returns `provider`) ·
`POST /speak` (`text` 2–1500, `lang`; `503` when no Google key, `502` when Google fails)

### `/api/agent` (auth)
`POST /ask` and `POST /ask/stream` (server-sent events) with the agent limiter ·
`PATCH /runs/:id/feedback` · `POST /actions/bookmark` · `GET /stats` ·
`GET /stats/all` (admin)

### `/api/quiz` (auth)
`POST /attempts` (`region`, `score` ≤ `total`, `total` ≥ 1) · `GET /attempts` · `GET /stats`

### `/api/library` (auth)
Collections: `GET /collections` · `POST /collections` (`name` 1–40) · `PATCH /collections/:id` ·
`DELETE /collections/:id` · `GET /collections/:id/articles` ·
`POST|DELETE /collections/:id/articles/:articleId` (max 20 collections per user, 200 articles each,
names unique per user). Notes: `GET /notes` · `PUT /notes/:articleId` (`text` 1–500) ·
`DELETE /notes/:articleId`

### `/api/admin` (auth + admin)
`GET /stats` · `GET /articles` · `POST /articles/:id/flag` (`reason` 3–300) ·
`POST /articles/:id/unflag` · `DELETE /articles/:id` · `POST /refresh` (`regions` 1–20, `limit`)

## Data the FastAPI service must read and write identically

Mongoose names the collections by pluralising the model name, and uses the database named in
`MONGODB_URI` (or `test` when the URI names none). `timestamps: true` means `createdAt` and
`updatedAt` on every document except `readings`.

| Collection | Indexes and expiry to recreate |
|---|---|
| `users` | unique `email`; unique sparse `googleId` |
| `articles` | unique `{title, region}`; `{region, fetchedAt:-1}`; `{region, category, publishedAt:-1}`; `{flagged, fetchedAt:-1}`; `{savedBy}`; text index named `ArticleTextIndex` (weights title 5, summary 3, description 1); **TTL 30 days on `fetchedAt`** |
| `comments` | `{article, createdAt:-1}` |
| `readings` | unique `{user, article}`; `{user, readAt:-1}`; **TTL 90 days on `readAt`** |
| `collections` | `{user, updatedAt:-1}`; unique `{user, name}` |
| `notes` | unique `{user, article}` |
| `quizattempts` | `{user, createdAt:-1}` |
| `agentruns` | `{user, createdAt:-1}`; `{createdAt:-1}`; **TTL 90 days on `createdAt`** |

Index options must match the existing ones exactly (names included); creating the same index with
different options fails with an `IndexOptionsConflict`.

## Environment variables (shared by both backends)

`MONGODB_URI` · `JWT_SECRET` · `JWT_EXPIRES_IN` · `CLIENT_URL` · `PORT` · `LOG_LEVEL` ·
`GROQ_API_KEY` · `NEWS_API_KEY` · `NEWS_AI_MODEL` · `AGENT_MODEL` · `AGENT_FALLBACK_MODEL` ·
`GOOGLE_TTS_API_KEY` · `GOOGLE_TRANSLATE_API_KEY` · `FIREBASE_PROJECT_ID` ·
`FIREBASE_CLIENT_EMAIL` · `FIREBASE_PRIVATE_KEY` · `SMTP_HOST` · `SMTP_PORT` · `SMTP_USER` ·
`SMTP_PASS` · `SMTP_FROM` · `NODE_ENV` (or `APP_ENV` for FastAPI)
