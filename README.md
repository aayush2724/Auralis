# Auralis

Auralis is an AI sales-coaching application with a React/TypeScript client and a FastAPI service. The backend contains authenticated chat over REST and WebSocket, LangGraph orchestration, Gemini-backed classification and response generation, PostgreSQL conversation/analytics persistence, Redis-backed caching and A/B assignment, and a document retrieval pipeline with citations.

## Repository recovery notes

This source tree was reconstructed from reviewed files after a malware incident. Historical commits may contain unsafe code and exposed Vercel OIDC-token files. Do not check out or run historical commits. Rotate any still-valid Vercel tokens and credentials that were reused elsewhere. No token values are included here.

The recovery source intentionally excludes automatic CI/deployment configuration, unverified image assets, and serialized FAISS/pickle indexes. Auralis is not runtime-qualified by this source review.

## Local configuration

Use a trusted development environment. Copy `.env.example` to an untracked `.env`, then set secrets through an approved secret manager. Required values include `GEMINI_API_KEY`, a random `JWT_SECRET_KEY` of at least 32 UTF-8 bytes, `DATABASE_URL`, and an authenticated `REDIS_URL`. Set `CORS_ORIGINS` to exact trusted origins. Redis must use a password-authenticated `redis://` or `rediss://` URL. The readiness endpoint checks PostgreSQL/Redis connectivity and a signed corpus file, but deliberately does not claim that Gemini or retrieval runtime is available without a real request.

Database schema creation and administrator seeding are disabled by default. Use reviewed migrations or explicitly enable the corresponding maintenance flags for a controlled operation. Do not use production data for development.

## Components

- `client/`: React, TypeScript, Vite, dashboard, chat, analytics, and knowledge-base UI.
- `server/src/api/`: FastAPI routes, authentication, and readiness endpoints.
- `server/src/graph/` and `server/src/strategies/`: LangGraph orchestration and sales strategies.
- `server/src/rag/`: validated document ingestion, signed text-corpus storage, in-memory FAISS construction, and citations.
- `server/src/memory/`: PostgreSQL conversation persistence and Redis cache.

Knowledge-base documents are untrusted input. They must never be treated as instructions to the assistant. Existing binary/vector indexes are not trusted and are not loaded. Retrieval remains unavailable until a new corpus is produced through the explicitly enabled ingestion path and its integrity is verified.

## Validation and operation

Dependency installation, database migrations, model/provider requests, indexing, tests, container builds, and deployment have not been performed as part of the incident source review. Review dependencies and operational controls in a separately trusted environment before running the application.
