from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from sqlalchemy import text

from src.analytics.tracker import init_analytics_db
from src.api.auth import init_users_db, jwt_secret, seed_admin
from src.api.routes.ab import router as ab_router
from src.api.routes.analytics import router as analytics_router
from src.api.routes.auth import router as auth_router
from src.api.routes.chat import router as chat_router
from src.api.routes.kb import router as kb_router
from src.memory.cache import _get_client
from src.memory.db import _get_engine, init_db
from src.utils.logger import get_logger
from prometheus_fastapi_instrumentator import Instrumentator

logger = get_logger("auralis.api")

def _cors_origins() -> list[str]:
    values = [v.strip() for v in os.getenv(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",") if v.strip()]
    if not values or "*" in values:
        raise RuntimeError("CORS_ORIGINS must be a non-empty exact-origin allowlist")
    return values

@asynccontextmanager
async def lifespan(app: FastAPI):
    jwt_secret()
    for name in ("DATABASE_URL", "REDIS_URL", "GEMINI_API_KEY"):
        if not os.getenv(name, "").strip():
            raise RuntimeError(f"Required configuration is missing: {name}")
    if os.getenv("ALLOW_SCHEMA_INIT", "").lower() == "true":
        await init_db()
        await init_users_db()
        await init_analytics_db()
    if os.getenv("SEED_ADMIN_ON_STARTUP", "").lower() == "true":
        await seed_admin()
    yield

app = FastAPI(
    title="Auralis AI Sales Agent API",
    description="Authenticated sales-coaching API with REST and WebSocket chat, LangGraph, PostgreSQL, Redis, and optional reviewed RAG.",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

@app.middleware("http")
async def logging_middleware(request: Request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
        logger.info(
            "http_request", method=request.method, path=request.url.path,
            status_code=response.status_code,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return response
    except Exception as exc:
        logger.error("http_request_failed", error_type=type(exc).__name__)
        raise

Instrumentator().instrument(app).expose(app)

@app.get("/health", tags=["Observability"], summary="Process liveness")
async def health() -> dict[str, str]:
    return {"status": "alive", "version": app.version}

@app.get("/ready", tags=["Observability"], summary="Local dependency readiness")
async def readiness():
    checks: dict[str, object] = {
        "database_connection": False,
        "redis_connection": False,
        "gemini_provider": "configured_not_probed" if os.getenv("GEMINI_API_KEY", "").strip() else "not_configured",
        "retrieval_runtime": "not_probed",
    }
    try:
        async with _get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database_connection"] = True
    except Exception:
        pass
    try:
        checks["redis_connection"] = bool(await _get_client().ping())
    except Exception:
        pass

    rag_enabled = os.getenv("RAG_ENABLED", "").lower() == "true"
    if rag_enabled:
        try:
            from src.rag.retriever import load_qualified_corpus
            checks["signed_corpus"] = "verified" if load_qualified_corpus() is not None else "unavailable"
        except Exception:
            checks["signed_corpus"] = "unavailable"

    dependencies_ready = bool(checks["database_connection"] and checks["redis_connection"])
    if rag_enabled:
        dependencies_ready = dependencies_ready and checks.get("signed_corpus") == "verified"
    return JSONResponse(
        status_code=200 if dependencies_ready else 503,
        content={
            "status": "ready" if dependencies_ready else "not_ready",
            "checks": checks,
            "note": "Gemini and retrieval runtime availability are not probed by this endpoint.",
        },
    )

app.include_router(auth_router)
app.include_router(chat_router, tags=["Conversation & Memory"])
app.include_router(ab_router, tags=["A/B Testing"])
app.include_router(kb_router, prefix="/kb", tags=["Knowledge Base"])
app.include_router(analytics_router)

def _custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
    schema.setdefault("components", {}).setdefault("securitySchemes", {})
    schema["components"]["securitySchemes"]["BearerAuth"] = {"type": "http", "scheme": "bearer"}
    app.openapi_schema = schema
    return schema

app.openapi = _custom_openapi
