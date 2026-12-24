"""
TATTVA FastAPI Application Entrypoint (Phase 5).

Run locally with:
    uvicorn src.api.main:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from src.api.deps import AppContainer
from src.api.routes_actions import router as actions_router
from src.api.routes_auth import router as auth_router
from src.api.routes_connectors import router as connectors_router
from src.api.routes_conversations import router as conversations_router
from src.api.routes_documents import router as documents_router
from src.api.routes_health import router as health_router
from src.api.routes_intelligence import router as intelligence_router
from src.model_router import ModelRouter


def create_app(
    db_path: Path | None = None,
    vector_dir: Path | None = None,
    kg_path: Path | None = None,
    upload_dir: Path | None = None,
    model_router: ModelRouter | None = None,
    enable_scheduler: bool | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        should_run = (
            enable_scheduler
            if enable_scheduler is not None
            else os.getenv("TATTVA_ENABLE_BACKGROUND_WORKER", "true").lower() == "true"
        )
        if should_run:
            app_instance.state.container.scheduler_worker.start()
        try:
            yield
        finally:
            if should_run:
                app_instance.state.container.scheduler_worker.stop(timeout_seconds=3.0)

    env_mode = (os.getenv("TATTVA_ENV") or "").strip().lower()
    is_prod = env_mode == "production"
    allow_multi_worker = os.getenv("TATTVA_ALLOW_UNSAFE_MULTI_WORKER", "false").strip().lower() == "true"
    for worker_env in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw_workers = (os.getenv(worker_env) or "").strip()
        if raw_workers and not allow_multi_worker:
            try:
                if int(raw_workers) > 1:
                    raise RuntimeError(
                        f"Unsupported multi-worker configuration ({worker_env}={raw_workers}). "
                        "TATTVA uses an in-process scheduler and in-memory rate limiters; run with 1 worker."
                    )
            except ValueError as exc:
                raise RuntimeError(f"Invalid {worker_env} value: {raw_workers!r}") from exc
    enable_docs = (
        os.getenv("TATTVA_ENABLE_DOCS", "false" if is_prod else "true").strip().lower() == "true"
    )
    behind_https = os.getenv("TATTVA_BEHIND_HTTPS", "false").strip().lower() == "true"

    application = FastAPI(
        title="TATTVA API",
        version="1.0.0",
        description=(
            "TATTVA — Personal Intelligence Operating System API (`/api/v1/`). "
            "Evidence before eloquence. Trust before autonomy. User control before automation."
        ),
        openapi_url="/api/v1/openapi.json" if enable_docs else None,
        docs_url="/api/v1/docs" if enable_docs else None,
        redoc_url="/api/v1/redoc" if enable_docs else None,
        lifespan=lifespan,
    )

    allowed_hosts_raw = os.getenv(
        "TATTVA_ALLOWED_HOSTS",
        "" if is_prod else "localhost,127.0.0.1,testserver",
    )
    allowed_hosts = [h.strip() for h in allowed_hosts_raw.split(",") if h.strip()]
    if is_prod:
        if not allowed_hosts or "*" in allowed_hosts:
            raise RuntimeError(
                "TATTVA_ALLOWED_HOSTS must be explicitly configured without wildcards in production."
            )
    if allowed_hosts:
        application.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    allowed_origins_raw = os.getenv(
        "TATTVA_CORS_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8501,http://127.0.0.1:8501",
    )
    allowed_origins = [o.strip() for o in allowed_origins_raw.split(",") if o.strip()]

    application.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    )

    application.state.container = AppContainer(
        db_path=db_path,
        vector_dir=vector_dir,
        kg_path=kg_path,
        upload_dir=upload_dir,
        model_router=model_router,
    )

    def _apply_security_headers(response: Any) -> Any:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if enable_docs:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' data: https:; "
                "style-src 'self' 'unsafe-inline' https:; "
                "script-src 'self' 'unsafe-inline' https:; "
                "frame-ancestors 'none'; base-uri 'self'"
            )
        else:
            response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        if behind_https:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @application.middleware("http")
    async def request_correlation_middleware(request: Request, call_next: Any) -> Any:
        request_id = request.headers.get("X-Request-ID") or f"req-{uuid.uuid4().hex[:12]}"
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return _apply_security_headers(response)

    @application.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "")
        resp = JSONResponse(
            status_code=exc.status_code,
            content={
                "error": "http_error",
                "detail": str(exc.detail),
                "request_id": request_id,
            },
            headers=exc.headers or {"X-Request-ID": request_id},
        )
        return _apply_security_headers(resp)

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "")
        resp = JSONResponse(
            status_code=500,
            content={
                "error": "internal_server_error",
                "detail": "An unexpected internal error occurred.",
                "request_id": request_id,
            },
            headers={"X-Request-ID": request_id},
        )
        return _apply_security_headers(resp)

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(conversations_router)
    application.include_router(documents_router)
    application.include_router(intelligence_router)
    application.include_router(actions_router)
    application.include_router(connectors_router)

    return application


app = create_app()
