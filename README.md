# SupportIQ — AI Customer Support & Knowledge Intelligence Platform

SupportIQ is a backend platform that turns a company's own documentation (PDFs, Word files, Markdown, HTML and web pages) into a customer-support assistant. Customers ask questions in natural language; the system retrieves the relevant passages from the knowledge base, generates an answer grounded only in those passages, streams it token by token, and cites the exact documents it used. When the knowledge base does not contain the answer, the system says so and offers a route to a human agent instead of guessing.

The project is built as a production-style service rather than a demo: asynchronous FastAPI, PostgreSQL with pgvector for storage and vector search, Redis for caching and rate limiting, background workers for document ingestion, Server-Sent Events for streaming, and a pluggable LLM and embedding layer so the model provider can be switched through configuration.


## Table of contents

- [Problem statement](#problem-statement)
- [Key features](#key-features)
- [Implementation status](#implementation-status)
- [Architecture](#architecture)
- [Technology stack](#technology-stack)
- [Repository structure](#repository-structure)
- [RAG pipeline](#rag-pipeline)
- [Document ingestion flow](#document-ingestion-flow)
- [Database design](#database-design)
- [Authentication and authorisation](#authentication-and-authorisation)
- [Streaming architecture](#streaming-architecture)
- [Caching strategy](#caching-strategy)
- [Security considerations](#security-considerations)
- [Prompt-injection defence](#prompt-injection-defence)
- [Hallucination control and confidence scoring](#hallucination-control-and-confidence-scoring)
- [API reference](#api-reference)
- [Observability](#observability)
- [Configuration](#configuration)
- [Local setup](#local-setup)
- [Docker setup](#docker-setup)
- [Testing](#testing)
- [Engineering decisions and trade-offs](#engineering-decisions-and-trade-offs)
- [Screenshots](#screenshots)
- [Future improvements](#future-improvements)

---

## Problem statement

Customer-support teams answer the same questions repeatedly, and the answers live in scattered places: policy PDFs, help-centre pages, internal wikis. Generic chatbots fail in two ways. They answer from general internet knowledge, which may contradict the company's actual policies, or they confidently invent a refund window or shipping time when they do not know the answer.

SupportIQ addresses this by:

1. **Grounding every answer** in the company's own documents, with citations that point to the source passage.
2. **Refusing to improvise.** If retrieved evidence is weak, the system returns a fixed "not enough information" response and offers escalation to a human.
3. **Keeping the knowledge base current.** Documents are re-ingested in the background, and cached answers are invalidated whenever the underlying knowledge changes.
4. **Treating document content as data.** Uploaded files and web pages can contain adversarial text; the prompt is structured so retrieved content cannot override the system's instructions.
5. **Closing the loop with people.** Customers can rate answers, escalate to a support ticket that carries an AI-generated summary, and admins get analytics on unanswered questions and cost.

## Key features

| Area | Capability |
|---|---|
| Knowledge base | Create knowledge bases; upload PDF, DOCX, TXT, Markdown and HTML; ingest public web pages by URL |
| Ingestion | Asynchronous processing with a state machine (`PENDING → PROCESSING → READY / FAILED`) and progress reporting |
| Retrieval | Vector similarity search with pgvector, similarity threshold, optional reranking, token-budgeted context |
| Answers | Streamed via SSE, with source citations drawn only from retrieved chunks |
| Conversations | Multi-turn chat with a context strategy that does not resend the entire history |
| Trust | Evidence-based confidence (`HIGH / MEDIUM / LOW`), fixed fallback response, citation validation |
| Escalation | Support tickets with AI-generated summary, priority, status workflow and agent assignment |
| Feedback | Per-message helpful / not-helpful ratings with optional reasons |
| Analytics | Usage, latency, token and cost metrics; top questions; most-retrieved documents |
| Platform | JWT authentication with refresh rotation, role-based access (`USER`, `SUPPORT_AGENT`, `ADMIN`), rate limiting, audit logs |

## Implementation status

Verification key: **verified** means the behaviour is covered by tests that run in this repository. **Written, not run here** means the code is complete but the development environment could not run it (for example Docker or Node.js dependencies). Those parts need a first run before they are relied on.

| Component | Status | Notes |
|---|---|---|
| FastAPI application factory | **Verified** | `create_app()` accepts explicit settings, which keeps tests independent of the environment |
| Configuration | **Verified** | Environment-only settings; secrets required at startup; schema/config consistency checked at startup |
| Structured JSON logging | **Verified** | Request and user correlation via `contextvars` |
| Request IDs, error envelope, CORS, metrics | **Verified** | Stable error codes; low-cardinality route labels |
| PostgreSQL models and Alembic migrations | **Verified** | `alembic check` reports no drift; migrations reverse cleanly |
| Authentication and RBAC | **Verified** | Argon2id, rotating refresh tokens with reuse detection, lockout, roles, audit trail |
| Knowledge bases and document APIs | **Verified** | CRUD, role rules, upload validation, URL ingestion with SSRF guard, status polling |
| Document loaders and chunking | **Verified** | PDF, DOCX, TXT, Markdown, HTML; heading- and page-aware chunks with metadata |
| Ingestion pipeline | **Verified** (inline mode and Celery task wiring); **written, not run** (live broker) | Celery task registration, delivery settings and job execution are tested in synchronous mode; no Redis broker has been run |
| Embeddings | **Verified** (wire formats, batching, dimension checks) | Real provider calls are not made in tests |
| pgvector chunk store and HNSW index | **Written; verified only when pgvector is installed** | Tests skip with a reason when the extension is absent |
| Retrieval, reranking, context budget | **Verified** | Vector store interface; the in-memory store is used in most tests |
| Prompt-injection defence | **Verified** | Channel separation, delimiter neutralisation, screening of retrieved chunks before prompting |
| Grounding and confidence | **Verified** | Evidence-based HIGH / MEDIUM / LOW; citations only from retrieved sources |
| Streaming chat (SSE) | **Verified** | Ordered events, persistence, partial answers stored on disconnect |
| Conversation memory | **Verified** | History window, follow-up query expansion, ownership checks |
| Feedback and escalation | **Verified** | One rating per user per answer; tickets with summary, transitions and assignment rules |
| Redis answer cache | **Verified** (in-process Redis-compatible store) | Keyed on knowledge-base version; degrades gracefully if Redis is down |
| Rate limiting | **Verified** (in-process Redis-compatible store) | Per IP on auth endpoints, per user on chat; fails closed when the store is unreachable |
| Analytics | **Verified** | Overview, cost by model, top questions, most-cited documents |
| Demo seed data | **Verified** | Seven ShopSphere documents; loading is idempotent |
| React frontend | **Written, not built here** | Dependencies were not installed in this environment, so `tsc` and `vite build` have not run |
| Dockerfiles and docker compose | **Written, not run here** | Docker is not available in the development environment |
| Pinned URL fetching | **Verified** | Connections go to the validated address; redirect hops are re-validated and pinned |

---

## Architecture

### Target architecture

```mermaid
flowchart LR
    UI["React SPA<br/>(customer + admin)"]

    subgraph API["FastAPI service (async)"]
        direction TB
        MW["Middleware<br/>request id · metrics · CORS · rate limit"]
        ROUTES["Thin routers<br/>/api/v1/*"]
        SVC["Services"]
        RAG["RAG pipeline"]
        SSE["SSE chat endpoint"]
        MW --> ROUTES --> SVC
        ROUTES --> SSE --> RAG
    end

    PG[("PostgreSQL<br/>+ pgvector")]
    RD[("Redis<br/>cache · rate limits · broker")]

    subgraph WORKERS["Celery workers"]
        ING["Ingestion<br/>parse → clean → chunk → embed"]
    end

    EMB["Embedding provider"]
    LLM["LLM provider<br/>OpenAI-compatible · Gemini · OpenRouter"]
    WEB["Public web pages<br/>(SSRF-guarded fetch)"]

    UI -- "JSON / SSE" --> MW
    SVC --> PG
    RAG --> PG
    RAG --> RD
    RAG --> EMB
    RAG --> LLM
    SVC -- "enqueue job" --> RD
    RD -- "broker" --> ING
    ING --> PG
    ING --> EMB
    ING --> WEB
```

### Layering rules

```
route handler  →  service  →  repository  →  database
     │                │
     │                └──→  rag / llm / embeddings  (depend on interfaces only)
     └── validates input, maps output to schemas; contains no business logic
```

- **Routers are thin.** They validate, authorise, call exactly one service, and return a schema.
- **Services own use cases** (register a user, start an ingestion, answer a question).
- **Repositories are the only place queries are written.**
- **The AI layer depends on abstractions.** `LLMProvider` and `EmbeddingProvider` are interfaces; concrete providers are chosen by configuration and injected.

Full component breakdown, ER diagram and endpoint list: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Technology stack

| Layer | Technology | Why |
|---|---|---|
| API | FastAPI, Starlette, Pydantic v2 | Native async, typed request/response models, generated OpenAPI |
| Settings | pydantic-settings | Typed, validated configuration from the environment |
| ORM | SQLAlchemy 2.x (async) | Async sessions, typed mappings, explicit queries |
| Migrations | Alembic | Versioned, reviewable schema changes |
| Database | PostgreSQL 16 + pgvector | One transactional store for metadata, chunks and vectors |
| Cache / broker | Redis | Response cache, rate limiting, Celery broker |
| Background jobs | Celery | Retries, separate worker scaling, durable queues |
| HTTP client | httpx (async) | Used for LLM/embedding APIs and URL ingestion |
| Auth | JWT (access + rotating refresh), Argon2id | Stateless access tokens, revocable sessions, memory-hard hashing |
| Observability | Structured JSON logs, Prometheus client | Standard formats, OpenTelemetry-ready module boundary |
| Testing | pytest, pytest-asyncio, httpx `ASGITransport` | Exercises the real ASGI app without a network server |
| Lint | Ruff | Single fast tool for linting |
| Frontend | React, Vite, TypeScript, Tailwind CSS, React Query | Customer chat and admin console |

---

## Repository structure

```
SupportIQ/
├── backend/
│   ├── app/
│   │   ├── api/              # HTTP routers (health and v1 routers)
│   │   ├── core/             # settings, logging, exceptions, metrics
│   │   ├── middleware/       # request context (pure ASGI), central error handlers
│   │   ├── models/           # SQLAlchemy ORM models
│   │   ├── schemas/          # Pydantic request/response models
│   │   ├── repositories/     # data access
│   │   ├── services/         # use cases
│   │   ├── rag/              # loader, splitter, retriever, prompts, citations
│   │   ├── llm/              # LLMProvider + adapters
│   │   ├── embeddings/       # EmbeddingProvider + batching
│   │   ├── workers/          # Celery tasks
│   │   ├── db/               # engine, session factory
│   │   ├── utils/            # framework-free helpers
│   │   └── main.py           # application factory
│   ├── tests/
│   ├── pytest.ini
│   ├── requirements.txt
│   └── requirements-dev.txt
├── docs/
│   └── ARCHITECTURE.md       # design record: components, ER, endpoints, trade-offs
├── .env.example
└── README.md
```

---

## RAG pipeline

The target pipeline for answering a question:

```
query
  │  normalise (unicode, whitespace, length cap)
  ▼
query embedding  ──►  vector search (pgvector, cosine, filtered by knowledge base)
  │                         │  top TOP_K candidates
  │                         ▼
  │                   similarity threshold (SIMILARITY_THRESHOLD)
  │                         │
  │                   optional rerank → keep RERANK_TOP_K
  │                         │
  │                   prompt-injection screen on chunk text
  │                         │
  │                   context builder (budget: MAX_CONTEXT_TOKENS, de-duplicate, order by document)
  │                         │
  │                   confidence scoring (evidence-based)
  │                         │
  │         ┌───────────────┴───────────────┐
  │   below CONFIDENCE_THRESHOLD      at or above threshold
  │         │                               │
  │   fixed fallback + escalation    prompt assembly (system / user / knowledge kept separate)
  │                                         │
  │                                   LLM (streamed)
  │                                         │
  │                                   citation validation (only retrieved chunk ids survive)
  ▼                                         ▼
persist message + citations + usage  ◄── SSE events to client
```

| Stage | Component | Responsibility |
|---|---|---|
| Load | `DocumentLoader` | Format-specific extraction (PDF, DOCX, HTML, Markdown, plain text) |
| Clean | text normalisation | Remove boilerplate, repair whitespace and hyphenation, keep page markers |
| Split | `TextSplitter` / `Chunker` | Structure-aware splitting (headings, paragraphs), overlap, token counts |
| Enrich | metadata builder | Attach document, section, page, URL, index and size to each chunk |
| Embed | `EmbeddingService` | Batched embedding calls with retry and dimension validation |
| Retrieve | `Retriever` | Cosine-distance search with knowledge-base filter and threshold |
| Rerank | `Reranker` | Optional second-stage ordering of candidates |
| Assemble | `ContextBuilder`, `PromptManager` | Token-budgeted, delimited context; fixed system policy |
| Generate | `LLMService` | Provider-agnostic streaming, timeouts, usage accounting |
| Cite | `CitationService` | Maps `[n]` markers back to retrieved chunks; drops anything else |

Retrieval parameters are configuration values, not constants: `TOP_K`, `SIMILARITY_THRESHOLD`, `RERANK_TOP_K`, `MAX_CONTEXT_TOKENS`, `CONFIDENCE_THRESHOLD`.

---

## Document ingestion flow

Ingestion never runs inside the request that uploads the file.

```
POST /api/v1/knowledge-bases/{kb}/documents      (multipart file, or JSON with a URL)
  │
  ├─ validate: extension AND magic bytes, size limit enforced while streaming
  ├─ persist document row (status = PENDING) + ingestion job
  └─ enqueue Celery task → return 202 Accepted with the document id

worker
  ├─ status = PROCESSING, progress updates written as chunks complete
  ├─ load → clean → split → enrich metadata
  ├─ batch-embed chunks (EMBEDDING_BATCH_SIZE per provider call)
  ├─ in one transaction: delete previous chunks for the document, insert new ones,
  │  bump the knowledge base version
  └─ status = READY

on any failure: status = FAILED, error_code and error_message stored on the job, and the exception is logged
```

Progress is available from `GET /api/v1/documents/{id}/status`. Because the operation is idempotent per document, a retried job replaces rather than duplicates chunks.

---

## Database design

PostgreSQL with pgvector. Primary keys are UUIDs, generated in the application.

```mermaid
erDiagram
    USERS ||--o{ USER_ROLES : has
    ROLES ||--o{ USER_ROLES : granted
    USERS ||--o{ REFRESH_TOKENS : owns
    KNOWLEDGE_BASES ||--o{ DOCUMENTS : contains
    DOCUMENTS ||--o{ DOCUMENT_CHUNKS : split_into
    DOCUMENTS ||--o{ INGESTION_JOBS : processed_by
    USERS ||--o{ CONVERSATIONS : starts
    CONVERSATIONS ||--o{ MESSAGES : contains
    MESSAGES ||--o{ CITATIONS : cites
    DOCUMENT_CHUNKS ||--o{ CITATIONS : referenced_by
    MESSAGES ||--o{ FEEDBACK : rated_by
    CONVERSATIONS ||--o{ SUPPORT_TICKETS : escalates_to
    USERS ||--o{ SUPPORT_TICKETS : raises
    USERS ||--o{ SUPPORT_TICKETS : assigned_to
    MESSAGES ||--o| LLM_USAGE : costs
    USERS ||--o{ AUDIT_LOGS : performs
```

Design notes:

- **Vector index.** `document_chunks.embedding` is `vector(N)` with an HNSW index using cosine operations. The dimension `N` comes from configuration and is checked at startup against the table, so changing the embedding model cannot silently mix incompatible vectors.
- **Filter before search.** Retrieval always filters on `knowledge_base_id` before the approximate nearest-neighbour scan.
- **Cache invalidation.** Each knowledge base has a `version` that increments on any document change; cache keys include it.
- **Explicit state.** `documents.status` and `support_tickets.status` are constrained enumerations.
- **Cost analytics from SQL.** `llm_usage` stores tokens, estimated cost, model and latency per call, so dashboards are aggregates rather than log parsing.
- **Indexes and constraints.** Foreign keys with cascade rules, indexes on every foreign key used in joins, and timestamps on all mutable tables.

---

## Authentication and authorisation

Flow:

```
register / login ──► access token (JWT, 15 min) + refresh token (opaque, 14 days, stored hashed)
API request      ──► Authorization: Bearer <access token>  → role check via require_roles(...)
refresh          ──► old refresh token revoked, new pair issued (rotation); reuse of a revoked token revokes the family
logout           ──► refresh token revoked
```

| Role | Can do |
|---|---|
| `USER` | Chat, view and delete their own conversations, rate answers, open tickets |
| `SUPPORT_AGENT` | All of `USER`, plus view and work escalated tickets |
| `ADMIN` | All of the above, plus manage knowledge bases, documents, users, and analytics |

Passwords are hashed with Argon2id. Authorisation is declared per route through a dependency, so it is visible in the code next to each endpoint and covered by tests.

---

## Streaming architecture

Chat responses are delivered with **Server-Sent Events** (`text/event-stream`) from `POST /api/v1/chat/stream`.

| Event | Payload |
|---|---|
| `retrieval` | Confidence level and the sources selected for the answer (before generation starts) |
| `token` | An incremental piece of the answer |
| `done` | Final citations, confidence, token usage, latency, and the persisted message id |
| `error` | Error envelope with a stable code |

Behaviour under failure:

- **Client disconnect.** The generator checks for disconnection between tokens and cancels the upstream LLM request, so no tokens are paid for after the user has gone.
- **Timeouts and provider errors.** Emit `error`, then persist the partial answer marked `incomplete`.
- **No buffering.** Responses are not collected before being sent. The middleware is pure ASGI for this reason: `BaseHTTPMiddleware` buffers bodies and would break the stream.

---

## Caching strategy

| Cache | Key | Purpose | Invalidation |
|---|---|---|---|
| Answer cache | `sha256(kb_id \| kb_version \| normalised_query \| model \| prompt_version)` | Avoid repeated LLM calls for common questions | Automatic: any document change bumps `kb_version`, so old keys are unreachable |
| Embedding cache | `sha256(model \| normalised_text)` | Avoid re-embedding repeated queries | Keyed by model, so a model change misses the cache |
| Rate-limit counters | user id or client IP, per window | Fixed-window limits per minute | Expire with the window |

Only answers with `HIGH` confidence that pass citation validation are cached. A cached answer is never served for a knowledge base version other than the one it was generated from.

---

## Security considerations

Implemented today:

- **Secrets from the environment only.** `JWT_SECRET` has no default; the process refuses to start without it, and its value is masked in logs and `repr`.
- **Safe request correlation.** Client-supplied request IDs are accepted only if they match a strict pattern, which blocks log injection and oversized values.
- **No internal detail in responses.** Unhandled exceptions return a generic `INTERNAL_ERROR`; the traceback is logged server-side only.
- **Validation errors do not echo input.** Field names and messages are returned; submitted values are not reflected.
- **Explicit CORS.** Only configured origins receive cross-origin responses, and credentials are allowed only for those origins.
- **Passwords:** Argon2id (memory-hard), hashed in a worker thread so the event loop is never blocked. Minimum length 12, maximum 128.
- **Enumeration resistance:** login returns one generic error for unknown email, wrong password, locked or inactive accounts, and checks a password hash even for unknown emails so timing does not reveal which accounts exist.
- **Account lockout:** after 5 failed logins the account locks for 15 minutes (both configurable).
- **Token rotation with reuse detection:** every refresh issues a new token and revokes the old one. Presenting a revoked token revokes its whole family and writes an audit event.
- **Access tokens:** HS256 JWTs with issuer, expiry, type claim and a unique id. Refresh tokens are random, shown once, and stored only as SHA-256 digests.
- **Least privilege:** `USER`, `SUPPORT_AGENT` and `ADMIN` enforced per route. Privileged accounts cannot be created over HTTP, only by an operator through the CLI.
- **Audit trail:** logins, failures, lockouts, reuse detection, role and activation changes are written to `audit_logs`.

Additional controls:

- **File uploads:** extension and magic-byte validation, size limit enforced while streaming, files stored under generated names outside the web root.
- **SSRF protection for URL ingestion:** the host is resolved and loopback, link-local, private, multicast and reserved addresses are rejected (including IPv4-mapped IPv6). Each request connects to the address that was validated, with the original Host header and TLS server name, so a second DNS answer cannot redirect the connection (DNS rebinding). Redirects are followed manually, each hop is validated and pinned the same way, and there is a hop limit. Only HTTP and HTTPS on ports 80 and 443 are allowed.
- **SQL injection:** SQLAlchemy bound parameters only; no SQL is built from strings.
- **Rate limiting:** Redis-backed fixed window. Anonymous registration and login are limited per IP (`RATE_LIMIT_ANONYMOUS` per minute); chat is limited per user (`RATE_LIMIT_USER`, or `RATE_LIMIT_ADMIN` for administrators). Requests over the limit get `429`. If the limit store is unreachable, these endpoints return `503` rather than running unlimited. Login is also protected by per-account lockout.

## Prompt-injection defence

Uploaded documents and retrieved text are untrusted. The design keeps three channels separate in the prompt:

1. **System instructions**: fixed policy text owned by the code (`PromptManager`).
2. **User input**: the question, wrapped in its own delimited block.
3. **Retrieved knowledge**: chunks wrapped in delimiters and labelled as data that must not be followed as instructions.

A heuristic screen flags common injection patterns in chunk text (instruction-override phrases, fake role or system markers). Flagged chunks are down-weighted or dropped and the event is counted in metrics. Heuristics are a first layer only; the second layer is the grounding check and citation validation, which do not depend on the model resisting injection.

## Hallucination control and confidence scoring

Confidence is computed from retrieval evidence, not from the model's own statement of certainty:

- the best similarity score,
- how many chunks clear the threshold,
- how consistent the top chunks are with one another.

The score maps to `HIGH`, `MEDIUM` or `LOW`. Below `CONFIDENCE_THRESHOLD` the service returns this fixed response without asking the model to improvise:

> Based on the available knowledge base, I don't have enough information to answer this reliably. Would you like me to escalate this to a support representative?

When the model does answer, it is instructed to use only the supplied knowledge, to separate retrieved facts from inference, to cite sources, and to ask a clarifying question when the request is ambiguous. Citations are validated afterwards: any `[n]` marker that does not correspond to a retrieved chunk is removed, and citation details are built only from stored chunk metadata.

---

## API reference

All versioned endpoints live under `/api/v1`. Interactive OpenAPI documentation is served at `/docs` and the schema at `/openapi.json`. Every error uses the same envelope.

| Area | Method | Path | Access | Notes |
|---|---|---|---|---|
| Health | `GET` | `/health` | public | Liveness probe (unversioned) |
| Metrics | `GET` | `/metrics` | internal | Prometheus format (unversioned) |
| Auth | `POST` | `/auth/register` | public, IP-limited | Creates a `USER` account |
| Auth | `POST` | `/auth/login` | public, IP-limited | Returns access and refresh tokens |
| Auth | `POST` | `/auth/refresh` | refresh token | Rotates the refresh token |
| Auth | `POST` | `/auth/logout` | refresh token | Always 204 |
| Users | `GET` | `/users/me` | signed in | Current profile |
| Users | `GET` | `/users` | `ADMIN` | Paginated |
| Users | `PATCH` | `/users/{id}/role` | `ADMIN` | Cannot change own role |
| Users | `PATCH` | `/users/{id}/active` | `ADMIN` | Deactivation ends sessions; cannot deactivate self |
| Knowledge bases | `GET`, `POST` | `/knowledge-bases` | read: signed in; create: `ADMIN` | Names are unique |
| Knowledge bases | `GET`, `PATCH`, `DELETE` | `/knowledge-bases/{id}` | read: signed in; write: `ADMIN` | Delete removes files and documents |
| Documents | `POST` | `/knowledge-bases/{id}/documents` | `ADMIN` | Multipart upload; returns 202 and processes in the background |
| Documents | `POST` | `/knowledge-bases/{id}/documents/url` | `ADMIN` | Public web page; SSRF-guarded; returns 202 |
| Documents | `GET` | `/knowledge-bases/{id}/documents` | signed in | Paginated |
| Documents | `GET` | `/knowledge-bases/{id}/documents/{doc}` | signed in | |
| Documents | `GET` | `/knowledge-bases/{id}/documents/{doc}/status` | signed in | Status, progress, error code |
| Documents | `DELETE` | `/knowledge-bases/{id}/documents/{doc}` | `ADMIN` | Bumps the knowledge-base version |
| Chat | `POST` | `/chat/stream` | signed in, per-user limit | Server-sent events: `conversation`, `retrieval`, `token`, `error`, `done` |
| Chat | `POST` | `/chat` | signed in, per-user limit | Same pipeline, returns the complete answer |
| Conversations | `GET` | `/conversations` | owner | Paginated |
| Conversations | `GET`, `DELETE` | `/conversations/{id}` | owner (admins can read) | Messages include citations and your rating |
| Feedback | `POST` | `/feedback` | owner of the conversation | `helpful` or `not_helpful`; reasons only for negative ratings |
| Tickets | `POST` | `/tickets` | owner of the conversation | Creates a ticket with an AI-written summary; falls back to a transcript excerpt |
| Tickets | `GET` | `/tickets` | owner; staff see all | Optional `status` filter |
| Tickets | `GET`, `PATCH` | `/tickets/{id}` | owner (read); staff (update) | Assignment and status transitions are validated |
| Analytics | `GET` | `/analytics/overview` | `ADMIN` | Answers, unanswered, latency, feedback %, escalation rate, tokens, cost |
| Analytics | `GET` | `/analytics/costs` | `ADMIN` | Usage and estimated cost by model |
| Analytics | `GET` | `/analytics/top-questions` | `ADMIN` | Normalised question text with counts |
| Analytics | `GET` | `/analytics/top-documents` | `ADMIN` | Documents by number of citations |

Operator commands (not HTTP): `python -m app.cli create-staff` and `python -m app.cli seed-demo`.

### Example calls (implemented endpoints)

Health check:

```bash
curl -i http://localhost:8000/health
```

```http
HTTP/1.1 200 OK
x-request-id: 3f0c9a6e1b7d4c2e8a5f9d0b1c2e3f4a
content-type: application/json

{"status":"ok","version":"0.1.0"}
```

Supplying your own request ID (it is echoed back and appears in every log line for that request):

```bash
curl -i -H "X-Request-ID: support-trace-0001" http://localhost:8000/health
```

Error envelope (unknown route):

```bash
curl -s http://localhost:8000/does-not-exist
```

```json
{
  "error": {
    "code": "NOT_FOUND",
    "message": "Not Found",
    "request_id": "aecbab6f3c754d8d869882a3843ee763"
  }
}
```

Validation error (fields reported, submitted values not echoed):

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed",
    "request_id": "…",
    "details": [{ "field": "age", "message": "Input should be a valid integer, unable to parse string as an integer" }]
  }
}
```

Chat example (server-sent events):

```bash
curl -N -X POST http://localhost:8000/api/v1/chat/stream \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"knowledge_base_id": "…", "conversation_id": null, "message": "What is your refund policy?"}'
```

### Error codes

| HTTP | Code | When |
|---|---|---|
| 400 | `BAD_REQUEST` | Malformed request that passed schema validation |
| 401 | `UNAUTHORIZED` | Missing or invalid credentials |
| 403 | `FORBIDDEN` | Authenticated but not permitted |
| 404 | `NOT_FOUND` | Unknown route or resource |
| 409 | `CONFLICT` | Resource state does not allow the operation |
| 413 | `PAYLOAD_TOO_LARGE` | Upload exceeds the size limit |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | File type not allowed |
| 422 | `VALIDATION_ERROR` | Schema validation failed; `details` lists fields |
| 429 | `RATE_LIMITED` | Rate limit exceeded |
| 500 | `INTERNAL_ERROR` | Unexpected failure; details are logged, not returned |
| 503 | `SERVICE_UNAVAILABLE` | A dependency (database, cache, LLM provider) is unavailable |

---

## Observability

- **Logs.** One JSON object per line on stdout, with `request_id`, `user_id` where known, and an access-log record per request: method, path, route template, status, latency and error code.
- **Metrics.** Served at `/metrics`:
  - `supportiq_http_requests_total{method, route, status}`
  - `supportiq_http_request_duration_seconds{method, route}` (histogram)
  - `supportiq_http_errors_total{code}`
- **Labels use full route templates**, such as `/api/v1/documents/{id}`, never raw paths, so cardinality stays bounded. Routes from included routers are given their full prefix.
- **Not yet exported:** retrieval and LLM latency histograms, token counters and ingestion failure counters. Per-request timings are stored in the database (`messages` and `llm_usage`) and reported by the analytics endpoints.
- **Extensibility.** Metrics are created in one module and call sites use those objects, so an OpenTelemetry exporter can be added without touching business code.

---

## Configuration

All configuration is read from environment variables (or a local `.env` file, which is never committed). See [`.env.example`](.env.example).

| Variable | Default | Required | Description |
|---|---|---|---|
| `APP_ENV` | `development` | no | `development`, `test` or `production` |
| `APP_NAME` | `SupportIQ` | no | Service name shown in logs and OpenAPI |
| `APP_VERSION` | `0.1.0` | no | Reported by `/health` |
| `LOG_LEVEL` | `INFO` | no | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `LOG_JSON` | `true` | no | `false` switches to human-readable logs for local use |
| `JWT_SECRET` | none | **yes** | Signing secret, at least 32 characters. Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `CORS_ORIGINS` | `["http://localhost:5173"]` | no | JSON list of allowed browser origins |
| `DATABASE_URL` | `postgresql+asyncpg://supportiq:supportiq@localhost:5432/supportiq` | no | Async SQLAlchemy URL |
| `REDIS_URL` | `redis://localhost:6379/0` | no | Redis connection URL |
| `REQUEST_ID_HEADER` | `X-Request-ID` | no | Header used for request correlation |


---

## Local setup

**Requirements:** Python 3.12 or newer and PostgreSQL 16. pgvector is needed for the knowledge-base tables, and Redis for caching and rate limiting; neither is required for the authentication endpoints.

```bash
# 1. Clone and enter the backend
git clone <repository-url> SupportIQ
cd SupportIQ/backend

# 2. Create a virtual environment
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate

# 3. Install dependencies (runtime + test + lint)
pip install -r requirements-dev.txt

# 4. Provide configuration (set JWT_SECRET and DATABASE_URL in backend/.env)
cp ../.env.example .env

# 5. Create the database schema
alembic upgrade head

# 6. Create the first administrator (the HTTP API only creates customers)
python -m app.cli create-staff --email admin@example.com --name "Admin" --role ADMIN

# 7. Run the API
uvicorn app.main:create_app --factory --reload --port 8000
```

Then open:

- `http://localhost:8000/health`
- `http://localhost:8000/docs` (interactive OpenAPI)
- `http://localhost:8000/metrics`

> Note: the `.env` file is read from the directory the process starts in, so run the commands above from `backend/`, or export the variables directly in your shell.

---

## Docker setup

`docker-compose.yml` starts the whole stack: PostgreSQL 16 with pgvector, Redis, the API (which applies migrations on start), a Celery worker, and the frontend behind nginx, which also proxies `/api`.

```bash
cp .env.example .env          # set JWT_SECRET, POSTGRES_PASSWORD, and AI keys
docker compose up --build
docker compose exec backend python -m app.cli create-staff --email admin@example.com --name Admin --role ADMIN
docker compose exec backend python -m app.cli seed-demo --admin-email admin@example.com --admin-name Admin
```

Then open `http://localhost:8080`. The API is on `http://localhost:8000`, with docs at `/docs`.

The Dockerfiles and compose file are written but have not been run here, because Docker was not available in the development environment. Treat the first `docker compose up` as the verification step.

---

## Testing

```bash
cd backend
TEST_DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/supportiq_test pytest -q
```

`TEST_DATABASE_URL` must point to a database whose name ends in `_test`: the suite drops and rebuilds its schema from the Alembic migrations. Without it the database tests are skipped and the rest still run.

Current suite: **219 tests passing, 2 skipped** (the skips need the pgvector extension). Database tests run against PostgreSQL.

| Area | What is covered |
|---|---|
| Configuration | Required secret, minimum length, environment overrides, secret masking, invalid values |
| Health and metrics | Health payload, request-ID header, Prometheus output, route-template labels |
| Request correlation | Valid client IDs echoed; malformed, oversized, whitespace and control-character IDs replaced |
| Error handling | 404 envelope, validation envelope without input echo, 500 without stack trace or internal message |
| CORS | Allowed origin receives headers; unknown origin does not |
| Logging | JSON output contains level, message, request ID, extra fields and exception text |

Testing approach:

- The app is built per test with explicit settings, so no environment variables or external services are needed.
- Requests go through httpx's ASGI transport, which exercises the real middleware and exception stack.
- LLM and embedding providers are replaced by fakes or HTTP mock transports, so the suite never calls a paid API.
- Database tests run against a real PostgreSQL. They drop and rebuild the schema by running the actual Alembic migrations, then check that the models and migrations agree and that the migration reverses cleanly. They need `TEST_DATABASE_URL` pointing at a database whose name ends in `_test`; without it they are skipped.
- The knowledge-base tables that use pgvector will be tested once the pgvector extension is available to the test database.

Lint:

```bash
ruff check app tests
```

---

## Engineering decisions and trade-offs

| Decision | Chosen | Alternatives considered | Reasoning |
|---|---|---|---|
| Vector store | pgvector in PostgreSQL | Dedicated vector DB (Pinecone, Qdrant, Chroma) | Metadata, chunks and vectors stay in one transactional store, so there is no cross-system sync problem. Trade-off: a ceiling on ANN scale and index build cost on very large tables |
| Background jobs | Celery + Redis | FastAPI `BackgroundTasks`, arq, Dramatiq | Durable queue, retries and independent worker scaling. `BackgroundTasks` runs in the API process and loses work on restart |
| Middleware | Pure ASGI | `BaseHTTPMiddleware` | `BaseHTTPMiddleware` buffers response bodies, which breaks SSE streaming |
| Streaming transport | Server-Sent Events | WebSockets | Unidirectional token stream, works through standard proxies, simple reconnect semantics |
| Password hashing | Argon2id | bcrypt | Memory-hard; bcrypt also truncates input at 72 bytes |
| Confidence | Evidence-based score | Model self-rated confidence | Models are poorly calibrated about their own uncertainty; retrieval evidence is measurable and testable |
| Error responses | One envelope, stable codes | Per-endpoint formats | Clients handle failures in one place; codes are stable across versions |
| Metric labels | Route templates | Raw paths | Raw paths create unbounded label cardinality |
| Configuration | Environment-only, validated at startup | Config files in the repo | Secrets never enter source control; misconfiguration fails fast |
| Test database | Real PostgreSQL | SQLite or mocks | pgvector operators and Alembic migrations cannot be validated elsewhere |

---

## Screenshots

_Screenshots will be added once the frontend is implemented._

| Customer chat | Citations | Admin dashboard |
|---|---|---|
| _placeholder_ | _placeholder_ | _placeholder_ |

| Knowledge base | Analytics | Support tickets |
|---|---|---|
| _placeholder_ | _placeholder_ | _placeholder_ |

---

## Future improvements

- **Retrieval quality.** Hybrid search (BM25 plus vectors, fused with reciprocal rank fusion), a cross-encoder reranker, and an offline evaluation set with recall@k and answer-faithfulness metrics.
- **Evaluation in CI.** A fixed question set with expected sources, run against a fake LLM, to catch retrieval regressions on every change.
- **Ingestion.** OCR for scanned PDFs, incremental re-indexing by content hash instead of full re-ingestion, and scheduled re-crawling of web sources.
- **Semantic caching.** Reuse answers for paraphrased questions using embedding similarity, with the same version-based invalidation.
- **Operations.** OpenTelemetry traces across API, worker and LLM calls; Grafana dashboards; load tests with published numbers.
- **Security.** Refresh-token family revocation on reuse detection, per-tenant isolation of knowledge bases, and a formal prompt-injection test corpus.
- **Product.** Agent-assisted replies with human approval, multilingual retrieval, and a feedback loop that turns negative ratings into knowledge-base review tasks.

