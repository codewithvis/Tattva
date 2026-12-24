"""
Health, Readiness, and Admin Diagnostics routes for `/api/v1/`.

Public endpoints (`/health`, `/ready`) return only minimal availability status
without exposing internal schema versions, vector/graph counts, or local paths.
Detailed operational diagnostics require an authenticated administrator session.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from src.api.deps import AppContainer, get_container, require_admin_user

router = APIRouter(prefix="/api/v1", tags=["Health & Operations"])


@router.get("/health")
def health_check() -> dict[str, Any]:
    """Minimal public liveness endpoint."""
    return {
        "status": "ok",
        "product": "TATTVA",
        "api_version": "v1",
    }


@router.get("/ready")
def readiness_check(container: AppContainer = Depends(get_container)) -> dict[str, Any]:
    """Minimal public readiness endpoint verifying database connectivity."""
    try:
        with container.db._connect() as conn:
            conn.execute("SELECT 1;").fetchone()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service not ready",
        ) from exc

    return {"status": "ready"}


@router.get("/admin/diagnostics")
def admin_diagnostics(
    _admin_user: dict[str, Any] = Depends(require_admin_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Protected administrator diagnostics endpoint."""
    try:
        with container.db._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
            ).fetchone()
            schema_version = int(row["v"]) if row else 0
            job_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM background_jobs GROUP BY status"
            ).fetchall()
            job_counts = {r["status"]: int(r["cnt"]) for r in job_rows}
            action_rows = conn.execute(
                "SELECT execution_status, COUNT(*) AS cnt FROM action_requests GROUP BY execution_status"
            ).fetchall()
            action_counts = {r["execution_status"]: int(r["cnt"]) for r in action_rows}
            audit_total = int(
                conn.execute("SELECT COUNT(*) AS cnt FROM audit_logs").fetchone()["cnt"]
            )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Diagnostics database unavailable",
        ) from exc

    return {
        "status": "ok",
        "product": "TATTVA",
        "api_version": "v1",
        "schema_version": schema_version,
        "vector_chunks": len(getattr(container.vector_store, "metadata", [])),
        "graph_edges": len(getattr(container.kg, "edges", [])),
        "background_jobs": job_counts,
        "action_executions": action_counts,
        "audit_events_total": audit_total,
    }


@router.get("/admin/operations")
def admin_operations(
    _admin_user: dict[str, Any] = Depends(require_admin_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Protected Admin Operations Dashboard endpoint (scheduler, worker, dead-letter, uncertain, connectors)."""
    scheduler_status = container.scheduler_worker.get_status()
    with container.db._connect() as conn:
        job_rows = conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM background_jobs GROUP BY status"
        ).fetchall()
        queue_counts = {r["status"]: int(r["cnt"]) for r in job_rows}

        dl_rows = conn.execute(
            "SELECT id, job_type, owner_id, attempts, max_attempts, error_message, updated_at FROM background_jobs WHERE status = 'dead_letter' ORDER BY updated_at DESC LIMIT 50"
        ).fetchall()
        dead_letter_jobs = [dict(r) for r in dl_rows]

        unc_rows = conn.execute(
            "SELECT id, owner_id, action_type, title, error_message, updated_at FROM action_requests WHERE execution_status = 'uncertain' ORDER BY updated_at DESC LIMIT 50"
        ).fetchall()
        uncertain_actions = [dict(r) for r in unc_rows]

        conn_rows = conn.execute(
            "SELECT id, owner_id, connector_type, display_name, endpoint_url, status, last_health_at, last_health_error FROM connector_accounts ORDER BY updated_at DESC LIMIT 50"
        ).fetchall()
        connectors = [dict(r) for r in conn_rows]

    return {
        "scheduler": scheduler_status,
        "queue_counts": queue_counts,
        "dead_letter_jobs": dead_letter_jobs,
        "uncertain_actions": uncertain_actions,
        "connectors": connectors,
    }


@router.post("/admin/jobs/{job_id}/retry-dead-letter")
def retry_dead_letter_job(
    job_id: str,
    _admin_user: dict[str, Any] = Depends(require_admin_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        job = container.jobs.retry_dead_letter(job_id)
        return {"job": job}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
