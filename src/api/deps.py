"""
FastAPI dependency injection, authentication, tenant context, and rate limiting.
"""
from __future__ import annotations

import ipaddress
import os
import threading
import time
from abc import ABC, abstractmethod
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi import Depends, Header, HTTPException, Request, status

from config import Config
from src.auth import AuthError
from src.database import ConversationDatabase
from src.embeddings import EmbeddingManager
from src.hybrid_retriever import HybridRetriever
from src.jobs import BackgroundJobManager
from src.knowledge_graph import KnowledgeGraphStore
from src.model_router import ModelRouter
from src.services.action_service import ActionService
from src.services.auth_service import AuthService
from src.services.connector_service import ConnectorService
from src.services.conversation_service import ConversationService
from src.services.document_service import DocumentService
from src.services.intelligence_service import IntelligenceService
from src.vector_store import FAISSVectorStore
from src.worker import TattvaSchedulerWorker


class RateLimiterBackend(ABC):
    """Abstract rate-limiter interface so a distributed backend (e.g., Redis) can replace in-process limits."""

    @abstractmethod
    def check(self, key: str) -> None:
        """Raise HTTPException(429) if `key` exceeds its allowed request budget."""


class InMemorySlidingWindowRateLimiter(RateLimiterBackend):
    """
    Single-process sliding-window rate limiter.

    Limitation: State is stored in-memory per Python process and is not shared
    across multiple workers or replicas.
    """

    def __init__(self, max_requests: int = 120, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            recent = [t for t in self._hits[key] if t > cutoff]
            if len(recent) >= self.max_requests:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Rate limit exceeded. Please try again shortly.",
                )
            recent.append(now)
            self._hits[key] = recent


SlidingWindowRateLimiter = InMemorySlidingWindowRateLimiter


class AppContainer:
    """Holds shared persistence, vector/graph stores, and application services."""

    def __init__(
        self,
        db_path: Path | None = None,
        vector_dir: Path | None = None,
        kg_path: Path | None = None,
        upload_dir: Path | None = None,
        model_router: ModelRouter | None = None,
    ) -> None:
        self.db = ConversationDatabase(db_path or Config.SQLITE_DB_PATH)
        self.embedder = EmbeddingManager(
            model_name=Config.EMBEDDING_MODEL,
            backend=Config.EMBEDDING_BACKEND,
        )
        self.vector_store = FAISSVectorStore(
            store_dir=vector_dir or Config.VECTORSTORE_DIR,
            embedding_model=self.embedder.model_name,
            backend=Config.VECTOR_BACKEND,
        )
        self.vector_store.load()
        self.kg = KnowledgeGraphStore(
            store_dir=kg_path.parent if kg_path else Config.VECTORSTORE_DIR
        )
        self.kg.load()
        self.retriever = HybridRetriever(
            vector_store=self.vector_store,
            embedding_manager=self.embedder,
        )
        self.jobs = BackgroundJobManager(self.db)
        self.model_router = model_router or ModelRouter()

        self.auth_service = AuthService(self.db)
        self.conversation_service = ConversationService(self.db)
        self.document_service = DocumentService(
            db=self.db,
            vector_store=self.vector_store,
            kg=self.kg,
            embedder=self.embedder,
            job_manager=self.jobs,
            upload_dir=upload_dir or Config.UPLOADED_DOCS_DIR,
        )
        self.intelligence_service = IntelligenceService(
            db=self.db,
            retriever=self.retriever,
            kg=self.kg,
            model_router=self.model_router,
        )
        self.action_service = ActionService(db=self.db, job_manager=self.jobs)
        self.connector_service = ConnectorService(db=self.db)
        self.scheduler_worker = TattvaSchedulerWorker(
            db=self.db,
            jobs=self.jobs,
            action_engine=self.action_service.engine,
        )
        self.rate_limiter = SlidingWindowRateLimiter()
        self.auth_rate_limiter = SlidingWindowRateLimiter(
            max_requests=int(os.getenv("TATTVA_AUTH_RATE_LIMIT", "12")),
            window_seconds=int(os.getenv("TATTVA_AUTH_RATE_WINDOW_SECONDS", "60")),
        )
        self.receipt_ip_rate_limiter = SlidingWindowRateLimiter(
            max_requests=int(os.getenv("TATTVA_RECEIPT_IP_RATE_LIMIT", "30")),
            window_seconds=int(os.getenv("TATTVA_RECEIPT_RATE_WINDOW_SECONDS", "60")),
        )
        self.receipt_connector_rate_limiter = SlidingWindowRateLimiter(
            max_requests=int(os.getenv("TATTVA_RECEIPT_CONNECTOR_RATE_LIMIT", "20")),
            window_seconds=int(os.getenv("TATTVA_RECEIPT_RATE_WINDOW_SECONDS", "60")),
        )


def _is_trusted_proxy(ip_str: str, trusted_raw: str) -> bool:
    if not trusted_raw or not ip_str:
        return False
    try:
        addr = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False
    for entry in trusted_raw.split(","):
        token = entry.strip()
        if not token:
            continue
        try:
            if "/" in token:
                if addr in ipaddress.ip_network(token, strict=False):
                    return True
            elif addr == ipaddress.ip_address(token):
                return True
        except ValueError:
            continue
    return False


def resolve_client_ip(request: Request) -> str:
    """Resolve client IP, honoring X-Forwarded-For only from explicitly trusted proxies."""
    peer_ip = request.client.host if request.client else "unknown"
    trusted_raw = os.getenv("TATTVA_TRUSTED_PROXIES", "").strip()
    if not trusted_raw or not _is_trusted_proxy(peer_ip, trusted_raw):
        return peer_ip

    xff = request.headers.get("X-Forwarded-For", "").strip()
    if not xff:
        return peer_ip
    parts = [p.strip() for p in xff.split(",") if p.strip()]
    for candidate in reversed(parts):
        if not _is_trusted_proxy(candidate, trusted_raw):
            return candidate
    return parts[0] if parts else peer_ip


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization Bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header; expected 'Bearer <token>'",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1].strip()


def get_current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    token = _extract_bearer_token(authorization)
    try:
        user = container.auth_service.validate_session(token)
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    client_host = resolve_client_ip(request)
    container.rate_limiter.check(f"{user['user_id']}:{client_host}")
    user_ctx = dict(user)
    user_ctx["_session_token"] = token
    return user_ctx


def require_admin_user(
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role required",
        )
    return current_user
