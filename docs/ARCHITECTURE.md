# SupportIQ — Architecture & Design Decisions

This document is the design baseline for the project. It is updated as phases land.
Status markers: **[done]** implemented and verified, **[planned]** designed but not built yet.

---

## 1. High-level architecture

```mermaid
flowchart LR
    subgraph Client
        UI[React + Vite SPA]
    end

    subgraph API["FastAPI (async)"]
        MW[Middleware: request id, metrics, CORS, rate limit]
        R[Thin routers /api/v1/*]
        SVC[Services]
        RAG[RAG pipeline]
        SSE[SSE streaming endpoint]
    end

    subgraph Data
        PG[(PostgreSQL + pgvector)]
        RD[(Redis)]
    end

    subgraph Workers
        CEL[Celery worker]
        ING[Ingestion: parse, clean, chunk, embed]
    end

    subgraph External
        LLM[LLM provider: OpenAI-compatible / Gemini / OpenRouter]
        EMB[Embedding provider]
        WEB[Public web pages - SSRF-guarded fetch]
    end

    UI -- JSON / SSE --> MW --> R --> SVC
    R --> SSE --> RAG
    SVC --> PG
    RAG --> PG
    RAG --> RD
    RAG --> LLM
    RAG --> EMB
    SVC -- enqueue --> RD
    RD -- broker --> CEL --> ING
    ING --> PG
    ING --> EMB
    ING --> WEB
```

**Layering rule:** `api` → `services` → `repositories` → `db`. Routes validate input, call one service, and map the result to a schema. No business logic and no ORM queries in routes. The AI layer (`llm/`, `embeddings/`, `rag/`) depends only on interfaces, never on a concrete provider.

## 2. Component breakdown

| Package | Responsibility |
|---|---|
| `app/core` | Settings (pydantic-settings, env only), structured logging, error types, request-id context |
| `app/middleware` | Pure ASGI middleware: request id, access log, Prometheus metrics. Pure ASGI (not `BaseHTTPMiddleware`) so SSE streams are not buffered |
| `app/api/v1` | Versioned routers: auth, users, knowledge-bases, documents, chat, conversations, feedback, tickets, analytics |
| `app/schemas` | Pydantic v2 request/response models (never ORM objects) |
| `app/models` | SQLAlchemy 2.x ORM models |
| `app/repositories` | Data access with `AsyncSession`; the only layer that writes queries |
| `app/services` | Use cases: auth, ingestion orchestration, chat, escalation, analytics |
| `app/rag` | `DocumentLoader`, `TextSplitter`, `Chunker`, `Retriever`, `Reranker`, `ContextBuilder`, `PromptManager`, `CitationService`, `RAGPipeline` |
| `app/llm` | `LLMProvider` ABC + `OpenAIProvider`, `GeminiProvider`, `OpenRouterProvider`, `LLMService` (cost/latency accounting) |
| `app/embeddings` | `EmbeddingProvider` ABC + implementations, `EmbeddingService` (batching) |
| `app/workers` | Celery app and ingestion tasks |
| `app/db` | Engine, session factory, declarative base |
| `app/utils` | Pure helpers (text normalisation, token estimation, URL validation) |

## 3. Request lifecycle

1. `RequestContextMiddleware` assigns `X-Request-ID` (honours a client value only if it matches `^[A-Za-z0-9._-]{8,64}$`, otherwise generates one), stores it in a `ContextVar`, and echoes it in the response.
2. Metrics timer starts. The route runs. Any `AppError` is mapped by a central handler to the envelope below. Unhandled exceptions are logged server-side with traceback and returned as a generic `INTERNAL_ERROR`.
3. On completion, one structured access-log line is emitted: `request_id, user_id, method, path, status, latency_ms, error_code`.

Error envelope (every error, every endpoint):

```json
{ "error": { "code": "DOCUMENT_PROCESSING_FAILED", "message": "Unable to process document", "request_id": "..." } }
```

## 4. Database ER design (planned — Phase 2)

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

Key decisions:
- **UUID primary keys** everywhere (safe to expose, no enumeration; generated in Python so a batch insert does not need a round trip).
- `document_chunks.embedding` is `vector(N)` with an **HNSW index** (`vector_cosine_ops`). `N` comes from the embedding config and is validated at startup against the table dimension, so a model swap cannot silently corrupt the index.
- `document_chunks (knowledge_base_id)` is indexed, and retrieval always filters on it before the ANN scan.
- `messages.kb_version` / `knowledge_bases.version` (incremented on any document change) feed the cache key (see §8).
- Soft state is explicit: `documents.status` in `PENDING | PROCESSING | READY | FAILED`, `support_tickets.status` in `OPEN | ASSIGNED | IN_PROGRESS | RESOLVED | CLOSED`.
- `llm_usage` stores tokens, estimated cost, model, and latency per call so analytics is a SQL aggregate, not a log parse.

## 5. API endpoint list (planned)

All routes are under `/api/v1`.

| Area | Method & path | Auth |
|---|---|---|
| Health | `GET /health`, `GET /metrics` (root, not versioned) | none |
| Auth | `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout` | none / refresh token |
| Users | `GET /users/me`, `GET /users`, `PATCH /users/{id}/role`, `PATCH /users/{id}/active` | any / ADMIN |
| Knowledge bases | `POST /knowledge-bases`, `GET /knowledge-bases`, `GET /knowledge-bases/{id}`, `PATCH`, `DELETE` | ADMIN (write), any authenticated (read) |
| Documents | `POST /knowledge-bases/{id}/documents` (multipart upload, 202), `POST /knowledge-bases/{id}/documents/url` (202), `GET .../documents`, `GET /documents/{id}`, `GET /documents/{id}/status`, `DELETE /documents/{id}` | ADMIN |
| Chat | `POST /chat/stream` (SSE), `POST /chat` (non-streaming) | USER+ |
| Conversations | `GET /conversations`, `GET /conversations/{id}`, `POST /conversations`, `DELETE /conversations/{id}` | owner / ADMIN |
| Feedback | `POST /feedback` (per message, idempotent per user+message), `GET /feedback/summary` | USER / ADMIN |
| Tickets | `POST /tickets`, `GET /tickets`, `GET /tickets/{id}`, `PATCH /tickets/{id}` (assign, status) | owner / SUPPORT_AGENT / ADMIN |
| Analytics | `GET /analytics/overview`, `GET /analytics/costs`, `GET /analytics/top-questions`, `GET /analytics/top-documents` | ADMIN |

## 6. Roles & authorisation

`USER` chats and reads their own conversations. `SUPPORT_AGENT` additionally reads and works escalated tickets. `ADMIN` manages knowledge bases, documents, users, and analytics. Authorisation is a FastAPI dependency (`require_roles(...)`) so it is declared on each route and tested.

## 7. Ingestion pipeline

```
upload/URL → store metadata (PENDING) → enqueue job → 202 Accepted
worker: PROCESSING → load/parse → clean → split → enrich metadata → batch embed → insert chunks → READY
on any exception: FAILED + error_code + error_message on the job (not swallowed)
```

- The API never parses or embeds. A 200 MB PDF cannot hold a request open.
- Progress is exposed through `GET /documents/{id}/status` (`status`, `progress`, `chunks_done`, `chunks_total`).
- Embeddings are generated in batches (configurable `EMBEDDING_BATCH_SIZE`) to cut round trips and provider cost.
- Ingestion is idempotent: re-running a job for a document replaces that document's chunks in one transaction.

## 8. Caching strategy (planned)

- **Response cache** in Redis keyed by `sha256(kb_id | kb_version | normalised_query | model | prompt_version)`. Including `kb_version` means any document change makes old keys unreachable, so stale answers are never served. Only answers with HIGH confidence and that passed the grounding check are cached.
- **Embedding cache** keyed by `sha256(model | normalised_text)` to avoid re-embedding repeated queries.
- Rate limiting uses Redis atomic counters (fixed window per minute) keyed by user id or client IP.

## 9. Streaming (planned)

`POST /chat/stream` returns `text/event-stream`. Events: `retrieval` (sources, before generation), `token` (incremental text), `done` (citations, confidence, usage), `error` (envelope). The generator checks `request.is_disconnected()` between tokens and cancels the upstream LLM call on disconnect. Provider timeouts and errors become an `error` event followed by the partial answer marked `incomplete=true` and persisted as such.

## 10. Security model

- Passwords: Argon2id (`argon2-cffi`). JWT access tokens are short-lived (15 min). Refresh tokens are opaque, stored hashed, rotated on each use, and revoked on logout.
- Secrets come only from the environment. The app refuses to start without `JWT_SECRET`.
- Uploads: extension **and** magic-byte check, size limit enforced while streaming (not after reading the whole body), files stored outside the web root under generated names.
- SSRF: URL ingestion resolves the host and rejects loopback, link-local, private, multicast, and reserved addresses, including IPv4-mapped IPv6. Redirects are followed manually, re-validated at each hop, and capped. Only `http`/`https` on ports 80/443 are allowed.
- SQL injection: SQLAlchemy bound parameters only; no string-built SQL.
- Prompt injection: see §11.
- CORS: explicit origin allow-list from settings; no wildcard with credentials.

## 11. Prompt-injection defence (planned)

Three channels, kept separate in the prompt:
1. `SYSTEM` — policy and rules, fixed in code (`PromptManager`).
2. `USER` — the question, wrapped and escaped in its own delimited block.
3. `KNOWLEDGE` — retrieved chunks, wrapped in delimiters and explicitly labelled as untrusted data that must not be followed as instructions.

Retrieved text is scanned by a heuristic detector (instruction-override phrases, role markers, fake tool or system tags). Hits are logged, the chunk is down-weighted or dropped, and the event is counted in metrics. Heuristics are a first layer, not a guarantee; the design assumes the model can still be influenced and relies on the grounding check and citation validation as the second layer.

## 12. Confidence & hallucination control (planned)

Confidence is computed from retrieval evidence, not from the model's self-report: top similarity score, number of chunks above threshold, and agreement between top chunks. The score maps to `HIGH | MEDIUM | LOW`. Below `CONFIDENCE_THRESHOLD` the system returns the fixed "not enough information" message and offers escalation, without calling the LLM to improvise. Citations are validated after generation: any `[n]` marker that does not map to a retrieved chunk is removed, and citations are built only from retrieved chunk metadata.

## 13. Observability

Structured JSON logs (stdlib `logging` with a JSON formatter, no extra dependency). Prometheus metrics at `/metrics`: request count and latency by route and status, error count by code, ingestion failures, retrieval and LLM latency histograms, token counters. Each metric is recorded through a small `metrics` module, so an OpenTelemetry exporter can replace or wrap it without touching call sites.

## 14. Configuration

All configuration is in `app/core/config.py` as a `Settings` object read from environment variables (see `.env.example`). Retrieval knobs (`TOP_K`, `SIMILARITY_THRESHOLD`, `RERANK_TOP_K`, `MAX_CONTEXT_TOKENS`, `CONFIDENCE_THRESHOLD`) and rate limits (`RATE_LIMIT_ANONYMOUS`, `RATE_LIMIT_USER`, `RATE_LIMIT_ADMIN`) are settings, not constants.

## 15. Key trade-offs (to discuss in interviews)

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Vector store | pgvector in Postgres | Pinecone / Qdrant / Chroma | One transactional store for metadata, chunks, and vectors; no sync problem between systems. Trade-off: ANN scale ceiling and HNSW build cost on large tables |
| Background jobs | Celery + Redis | arq, Dramatiq, FastAPI BackgroundTasks | Retries, visibility, separate worker scaling. BackgroundTasks runs in the API process and loses work on restart |
| Middleware | Pure ASGI | `BaseHTTPMiddleware` | `BaseHTTPMiddleware` buffers/complicates streaming responses |
| Streaming | SSE | WebSockets | One-directional token stream, works through standard proxies, auto-reconnect |
| Passwords | Argon2id | bcrypt | Memory-hard; bcrypt is acceptable but caps passwords at 72 bytes |
| Hallucination control | Evidence-based confidence | Model self-rated confidence | Models are poorly calibrated about their own uncertainty |

## 16. Implementation roadmap & status

| Phase | Scope | Status |
|---|---|---|
| 1 | Architecture + repository setup, config, errors, logging, request ids, health | **[done]** |
| 2 | Database models + Alembic | done (verified) |
| 3 | Authentication (register/login/refresh/logout, RBAC) | done (verified) |
| 4 | Knowledge-base / document APIs | done (verified) |
| 5 | Ingestion worker (Celery) | done (inline verified; Celery not run) |
| 6 | Embeddings + pgvector | done (pgvector store verified only with the extension installed) |
| 7 | RAG retrieval | done (verified) |
| 8 | LLM provider abstraction | done (verified with mock transports) |
| 9 | Streaming chat (SSE) | done (verified) |
| 10 | Conversation memory | done (verified) |
| 11 | Feedback + escalation | done (verified) |
| 12 | Redis caching + rate limiting | done (verified with an in-process Redis-compatible store) |
| 13 | Analytics | done (verified) |
| 14 | React frontend | written, not built in this environment |
| 15 | Testing hardening | planned |
| 16 | Docker / docker compose | written, not run in this environment |
| 17 | Security review | planned |
| 18 | Performance | planned |
| 19 | README + seed data | done (seed verified) |

Environment note: Phases 2, 5–7, and 16 need PostgreSQL with pgvector and Redis. Those services are not installed on the current development machine, and Docker is not available, so those phases can only be verified after the services are running locally or in CI.
