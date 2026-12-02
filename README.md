# Intelligent Document Assistant (Advanced Hybrid RAG)

A document Q&A application using FastAPI, PostgreSQL/pgvector, Gemini embeddings and Groq. The interface is server-rendered Jinja templates with a small amount of vanilla JavaScript, served by the same FastAPI process as the JSON API. Original uploads can be kept in a private Supabase Storage bucket while searchable chunks remain in PostgreSQL/pgvector.

## Features

- Admin-managed shared knowledge base; ordinary users have private chat histories.
- Argon2 password hashing, server-controlled roles, environment-supplied JWT secret, token revocation on logout, login/registration/chat rate limiting, security headers and ownership checks.
- Page-aware PDF extraction, TXT/Markdown/CSV support, configurable token-aware chunking, batched normalized embeddings, duplicate document detection.
- Cosine vector retrieval + full-text candidate search, candidate-local BM25, reciprocal rank fusion, optional local cross-encoder reranking and optional history-aware query rewriting.
- Document filtering, insufficient-evidence responses, persisted source excerpts and page references, retrieval and generation latency.
- Streaming answers over Server-Sent Events, rendered token by token as the model writes.
- Durable Postgres ingestion jobs with lease recovery and retries, optional Redis query embedding caching, Docker Compose and test suite.

## Architecture

```mermaid
flowchart TD
    UI[Browser<br/>Jinja + tiny JS] --> APP[FastAPI<br/>pages + JSON API]
    APP --> Q[Ingestion jobs]
    Q --> W[Worker]
    W --> P[Page-aware parsing]
    P --> E[Batch embeddings]
    E --> DB[(Postgres + pgvector)]
    APP --> H[History-aware rewrite]
    H --> R[Dense + lexical retrieval]
    DB --> R
    R --> F[BM25 + RRF]
    F --> X[Optional reranker]
    X --> L[Groq generation]
    L -->|SSE tokens| UI
```

There are two processes (three in Compose): the web/API process, which renders pages and answers JSON requests, and the ingestion worker. Collapsing the UI into the API removes a network hop per page load and removes the second cookie store the old Streamlit frontend needed.

## Local setup

Use Python 3.11+ and a PostgreSQL database with pgvector. Supabase works out of the box: create a project, enable the `vector` extension, and copy the **Session pooler** connection string into `DATABASE_URL` (change the scheme to `postgresql+psycopg`). Create a Groq API key at https://console.groq.com/keys and ensure the machine can reach `api.groq.com`.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
```

Edit `.env` to set your actual database URL, a **new random JWT secret**, and `GROQ_API_KEY`. Do not reuse credentials from the original repository. For example, generate a random secret locally with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.

```bash
python -m backend.init_db
python -m backend.create_admin
./dev.sh
```

`./dev.sh` starts the web app and the ingestion worker together and reloads on code changes; Ctrl+C stops both. To run them in separate terminals instead:

```bash
uvicorn backend.main:app --reload
python -m backend.worker
```

Open http://localhost:8000, sign in as the provisioned admin, and use **Library** to upload documents. Documents and ingestion jobs are private to the account that uploaded them; RAG only searches that account's library. Uploads show Queued, Indexing, Ready, or Failed automatically, and the page stops polling once the queue is idle. Once a document is Ready it appears in the Chat source picker without a manual refresh. The default free-tier profile limits files to 5 MB, 200 PDF pages, 5,000 chunks, 20 uploads per hour and 3 active jobs per user. Register other users from `/signup`.

## Authentication

Sign-in issues a short-lived JWT in an **HttpOnly, SameSite=Lax** cookie (`di_session`); session tokens are never readable from JavaScript or exposed in URLs. Password fields carry a show/hide toggle that changes the input type in place and keeps its `aria-pressed`/label state in sync, so nothing is sent to the server or logged. Form posts carry a double-submit CSRF token (`di_csrf` cookie plus a hidden `csrf_token` field) which is compared server-side. Signing out revokes the token server-side by bumping `token_version` and clears both cookies. A browser refresh keeps the session until the cookie expires.

## Pages

| Route | Purpose |
|---|---|
| `/` | Signed-in landing page; redirects to `/chat` |
| `/signin`, `/signup`, `/signout` | Authentication |
| `/chat` | Most recently active conversation, or a blank desk |
| `/chat/new` | Always a blank desk; the conversation is created on the first question |
| `/c/{id}` | One conversation with its message history |
| `POST /c/{id}/delete` | Delete one of your conversations and its messages |
| `/library` | Upload, ingestion queue and indexed documents |
| `/admin` | Admin-only system status and retrieval settings |

Pages share one layout, one stylesheet and a few small scripts: the streaming composer (`chat-stream.js`), shared confirmation for destructive forms (`confirm.js`), and library drag-and-drop/polling (`upload-drop.js`, `library.js`). There is no build step and no JavaScript framework.

Chat history lives in PostgreSQL, per account. The sidebar is grouped by the **last message** (Today, Yesterday, Previous 7 days, Older), so resuming an old chat moves it back to the top, and each row has a delete button (CSRF-protected, with a confirmation). Conversations whose first turn never produced a question stay out of the sidebar. Every stored question has an answer: if a turn fails before anything is generated its question is removed, and a partial answer is kept when the connection drops mid-stream.

## Project layout

```text
backend/
├── api/                # JSON endpoints: auth, documents, conversations, system
├── services/           # retrieval, generation, turn streaming, documents, storage
├── models.py           # SQLAlchemy schema
├── worker.py           # ingestion worker
└── main.py             # FastAPI app; mounts the JSON API and the web pages
web/
├── routes/             # page handlers: auth, home, chat, library, admin
├── templates/          # Jinja templates and macros
├── static/css/         # design tokens and all styles
├── static/js/          # streaming composer + ingestion polling
├── security.py         # cookie session, CSRF, sign-in redirect
└── templating.py       # render() helper and filters
tests/                  # unit and page tests (no Streamlit required)
evaluation/             # retrieval benchmark harness
```

## Docker Compose

Copy `.env.example` to `.env`, set `DATABASE_URL` (Supabase session-pooler URI or any pgvector PostgreSQL instance), a new JWT secret and `GROQ_API_KEY`, then:

```bash
docker compose up -d --build
docker compose exec api python -m backend.create_admin
```

Compose runs the API (pages and JSON), the ingestion worker and a Redis cache container. The database is **external** and comes from `DATABASE_URL` (for example Supabase); there is no bundled database service, so `docker compose down -v` does not delete your data. Configure the private Supabase Storage bucket variables to keep original uploads in cloud storage; otherwise local development falls back to temporary database payloads. Gemini handles embeddings by default and Groq handles answer generation. Install `requirements-local.txt` only when using local embeddings or reranking.

## Configuration

| Key | Default |
|---|---|
| EMBEDDING_MODEL | sentence-transformers/all-MiniLM-L6-v2 |
| EMBEDDING_PROVIDER | gemini |
| GEMINI_EMBEDDING_MODEL | gemini-embedding-001 |
| EMBEDDING_DIMENSION | 384 (fixed schema; changes require migration/reindex) |
| CHUNK_TOKENS | 220 |
| OVERLAP_TOKENS | 32 |
| CANDIDATE_COUNT | 24 per retriever |
| TOP_K | 5 |
| MIN_COSINE_SIMILARITY | 0.35 (calibrate on a labeled dataset) |
| ENABLE_HYBRID | true |
| ENABLE_RERANKING | false |
| ENABLE_QUERY_REWRITING | false |
| GROQ_API_KEY | required |
| GROQ_MODEL | openai/gpt-oss-20b |
| GROQ_BASE_URL | https://api.groq.com/openai/v1 |
| GROQ_MAX_COMPLETION_TOKENS | 1024 |
| REDIS_URL | optional |
| STORAGE_PROVIDER | auto (`supabase` in deployment) |
| SUPABASE_URL | required for cloud originals |
| SUPABASE_SERVICE_ROLE_KEY | required for cloud originals |
| STORAGE_BUCKET | documents |

BM25 statistics are computed within lexical candidates, not across the entire corpus. PostgreSQL full-text search supplies independent lexical candidates. Fusion scores are ranking signals, not calibrated probabilities. Page references are retrieved evidence; the model may still make unsupported claims.

## API

The JSON API is unchanged and remains available for scripts and tests alongside the pages.

| Method | Endpoint | Purpose |
|---|---|---|
| POST | /register | Create normal user |
| POST | /login | Obtain JWT |
| GET | /me | Read the signed-in user's profile |
| POST | /logout | Revoke the user's existing tokens |
| POST | /upload | Queue document ingestion |
| GET | /ingest/jobs | View recent ingestion jobs |
| GET | /ingest/jobs/{job_id} | View one owned ingestion job |
| GET | /documents | List the account's indexed documents |
| DELETE | /documents/{id} | Remove document |
| POST | /conversations/start | Create chat |
| GET | /conversations/list | List owned chats |
| GET | /conversations/messages/{id} | Read owned chat messages |
| POST | /conversations/chat | Ask a question with optional document IDs |
| POST | /conversations/chat/stream | Same turn, streamed as SSE |
| DELETE | /conversations/delete/{id} | Delete owned chat |
| GET | /health | Database connectivity |
| GET | /system/status | Admin-only health view |

SSE frames: `status` (`rewriting`, `retrieving`), `sources` (emitted before the first token), `token`, `done`, `error`.

API documentation: http://localhost:8000/docs.

## Tests and evaluation

```bash
python -m unittest discover -s tests -v
python -m evaluation.run --user-id <account-id>
```

Two manual harnesses drive the running app end to end:

```bash
./dev.sh                                                   # in another shell
.venv/bin/python tests/live_ui_check.py http://127.0.0.1:8000
.venv/bin/python tests/browser_check_password_toggle.py http://127.0.0.1:8000
```

The first exercises sign-up, sign-in, upload, the SSE stream and sign-out against the database and removes its throwaway account. The second needs Google Chrome and verifies the password toggles with real pointer clicks.

`tests/test_api.py` and the evaluation runner need a reachable PostgreSQL database. The page tests use FastAPI's `TestClient` with an in-memory fake session and need no database or network access. The evaluation runner requires the sample PDFs (in `tests/fixtures/documents/`) to be indexed in the configured database. Ten verified document-level starter queries are provided. All five original sample PDFs are single-page roadmaps, so this evaluation cannot measure passage-level or page-level retrieval precision; add a larger corpus and human-labeled passage references for a credible benchmark.

Run dense retrieval (`ENABLE_HYBRID=false`), hybrid retrieval and hybrid + reranker (`ENABLE_RERANKING=true`) on the same indexed corpus. Compare document recall, reciprocal rank and latency; then expand with human-reviewed correctness, faithfulness, citation accuracy, abstention and P95 latency. No benchmark results are claimed here.

## Upgrade from v1

**Use a new database for this version.** The original schema has no page metadata, chunk index or job table and stores passwords in plaintext. The bootstrap deliberately rejects the old chunk schema. Back up existing data, rotate the original credentials, provision new accounts with hashed passwords, and re-upload your original documents to regenerate page-aware normalized vectors. Existing chat data is not automatically migrated. Do not delete the original database. `python -m backend.init_db` adds the `token_version` column used for logout/token revocation to an existing compatible database; tokens issued before that upgrade are rejected and users must sign in again. On upgrade to per-user document privacy, legacy documents and queued jobs without a recorded owner stay inaccessible and are excluded from RAG; re-upload them from the account that should own them.

## Before public deployment

This is a production-oriented foundation, not a production certification. Validate PostgreSQL/pgvector queries, workers and Groq against a real deployment; run representative load and RAG evaluation tests. Login, registration and chat rate limiting is process-local; replace it with a shared Redis-backed limiter or enforce limits at the reverse proxy when running multiple API workers. Add TLS, reverse-proxy request limits, backups and monitoring, explicit versioned migrations, OCR, hierarchical summaries, stronger citation verification, and operational alerts.

## License

Original repository did not specify a license. Obtain the author's approval before redistributing or publishing modified source.
