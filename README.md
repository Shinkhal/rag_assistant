# Intelligent Document Assistant (Advanced Hybrid RAG)

A document Q&A application using FastAPI, PostgreSQL/pgvector, Gemini embeddings, Groq and Streamlit. Original uploads can be kept in a private Supabase Storage bucket while searchable chunks remain in PostgreSQL/pgvector.

## Features

- Admin-managed shared knowledge base; ordinary users have private chat histories.
- Argon2 password hashing, server-controlled roles, environment-supplied JWT secret, token revocation on logout, login/registration/chat rate limiting, security headers and ownership checks.
- Page-aware PDF extraction, TXT/Markdown/CSV support, configurable token-aware chunking, batched normalized embeddings, duplicate document detection.
- Cosine vector retrieval + full-text candidate search, candidate-local BM25, reciprocal rank fusion, optional local cross-encoder reranking and optional history-aware query rewriting.
- Document filtering, insufficient-evidence responses, persisted source excerpts and page references, retrieval and generation latency.
- Durable Postgres ingestion jobs with lease recovery and retries, optional Redis query embedding caching, Docker Compose and test suite.

## Architecture

```mermaid
flowchart TD
    UI[Streamlit] --> API[FastAPI]
    API --> Q[Ingestion jobs]
    Q --> W[Worker]
    W --> P[Page-aware parsing]
    P --> E[Batch embeddings]
    E --> DB[(Postgres + pgvector)]
    API --> H[History-aware rewrite]
    H --> R[Dense + lexical retrieval]
    DB --> R
    R --> F[BM25 + RRF]
    F --> X[Optional reranker]
    X --> L[Groq generation]
    L --> UI
```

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
uvicorn backend.main:app --reload
```

`uvicorn backend.main:app --reload` serves only the API. To run the API, worker and UI together (one command, Ctrl+C stops all):

```bash
./dev.sh
```

Or start the remaining two services in separate terminals:

```bash
python -m backend.worker
streamlit run frontend/app.py
```

Open http://localhost:8501, log in as the provisioned admin, and navigate to Documents to upload sample files from `uploads/`. Documents and ingestion jobs are private to the account that uploaded them; RAG only searches that account's library. Uploads show Queued, Indexing, Ready, or Failed automatically; once a job is Ready, the document is added to the Chat picker without a manual refresh. The default free-tier profile limits files to 5 MB, 200 PDF pages, 5,000 chunks, 20 uploads per hour and 3 active jobs per user. Register other users separately.

Sign-in tokens are kept only in Streamlit server-side session state; they are never written to a JavaScript-readable cookie or URL. A browser refresh or reopened tab requires signing in again. Signing out revokes the token server-side and clears the session. The workspace includes searchable conversation history, document filters, individual message citations, response timing, ingestion status, document management and a System health view. Real-time token streaming and original PDF preview are not implemented by the current backend.

API documentation: http://localhost:8000/docs.

## Frontend layout

The Streamlit client is split into a small package; `streamlit_app.py` remains as a compatibility launcher.

```text
frontend/
├── app.py              # entry point: page config, auth gate, router
├── core/
│   ├── config.py       # API base URL, allowed upload types
│   ├── state.py        # session defaults, notices, is_admin()
│   ├── session.py      # server-side sign-in session and restore
│   └── api.py          # API client (call, upload_documents)
├── ui/
│   ├── styles.py       # global CSS and colour tokens
│   └── components.py   # topbar, metric cards, doc rows, source cards
└── views/
    ├── auth.py         # sign in and create account
    ├── sidebar.py      # navigation, chat history, account
    ├── chat.py         # conversation and document panel
    ├── documents.py    # upload, ingestion jobs, remove document
    └── system.py       # admin status
```

## Docker Compose

Copy `.env.example` to `.env`, set `DATABASE_URL` (Supabase session-pooler URI or any pgvector PostgreSQL instance), a new JWT secret and `GROQ_API_KEY`, then:

```bash
docker compose up -d --build
docker compose exec api python -m backend.create_admin
```

Compose runs the API, worker, Streamlit frontend and a Redis cache container. The database is **external** and comes from `DATABASE_URL` (for example Supabase); there is no bundled database service, so `docker compose down -v` does not delete your data. Configure the private Supabase Storage bucket variables to keep original uploads in cloud storage; otherwise local development falls back to temporary database payloads. Gemini handles embeddings by default and Groq handles answer generation. Install `requirements-local.txt` only when using local embeddings or reranking.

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

| Method | Endpoint | Purpose |
|---|---|---|
| POST | /register | Create normal user |
| POST | /login | Obtain JWT |
| GET | /me | Read the signed-in user's profile |
| POST | /logout | Revoke the user's existing tokens |
| POST | /upload | Queue document ingestion (admin) |
| GET | /ingest/jobs | View recent ingestion jobs (admin) |
| GET | /ingest/jobs/{job_id} | View one owned ingestion job (admin) |
| GET | /documents | List shared indexed documents |
| DELETE | /documents/{id} | Remove document (admin) |
| POST | /conversations/start | Create chat |
| GET | /conversations/list | List owned chats |
| GET | /conversations/messages/{id} | Read owned chat messages |
| POST | /conversations/chat | Ask question with optional document IDs |
| DELETE | /conversations/delete/{id} | Delete owned chat |
| GET | /health | Database connectivity |
| GET | /system/status | Admin-only health view |

## Tests and evaluation

```bash
python -m unittest discover -s tests -v
python -m evaluation.run --user-id <account-id>
```

The evaluation runner requires the sample PDFs to be indexed in the configured PostgreSQL database. Ten verified document-level starter queries are provided. All five original sample PDFs are single-page roadmaps, so this evaluation cannot measure passage-level or page-level retrieval precision; add a larger corpus and human-labeled passage references for a credible benchmark.

Run dense retrieval (`ENABLE_HYBRID=false`), hybrid retrieval and hybrid + reranker (`ENABLE_RERANKING=true`) on the same indexed corpus. Compare document recall, reciprocal rank and latency; then expand with human-reviewed correctness, faithfulness, citation accuracy, abstention and P95 latency. No benchmark results are claimed here.

## Upgrade from v1

**Use a new database for this version.** The original schema has no page metadata, chunk index or job table and stores passwords in plaintext. The bootstrap deliberately rejects the old chunk schema. Back up existing data, rotate the original credentials, provision new accounts with hashed passwords, and re-upload your original documents to regenerate page-aware normalized vectors. Existing chat data is not automatically migrated. Do not delete the original database. `python -m backend.init_db` adds the `token_version` column used for logout/token revocation to an existing compatible database; tokens issued before that upgrade are rejected and users must sign in again. On upgrade to per-user document privacy, legacy documents and queued jobs without a recorded owner stay inaccessible and are excluded from RAG; re-upload them from the account that should own them.

## Before public deployment

This is a production-oriented foundation, not a production certification. Validate PostgreSQL/pgvector queries, workers and Groq against a real deployment; run representative load and RAG evaluation tests. Login, registration and chat rate limiting is process-local; replace it with a shared Redis-backed limiter or enforce limits at the reverse proxy when running multiple API workers. Add TLS, reverse-proxy request limits, backups and monitoring, explicit versioned migrations, OCR, response streaming, hierarchical summaries, stronger citation verification, and operational alerts.

## License

Original repository did not specify a license. Obtain the author's approval before redistributing or publishing modified source.
