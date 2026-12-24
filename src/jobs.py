"""
Durable SQLite-backed background job manager for TATTVA (Phase 5 + Phase 10).

Supports:
- Durable job states (`pending`, `running`, `completed`, `failed`, `dead_letter`)
- Strict `owner_id` and `tenant_id` scoping
- Idempotency keys to prevent duplicate ingestion / deletion / reindex jobs
- Worker leases (`worker_id`, `lease_expires_at`), lease renewal, and fencing tokens
- Bounded exponential retry backoff (`next_retry_at`) and dead-letter transitions
- Interrupted / expired-lease job recovery on startup and during worker ticks
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from src.database import ConversationDatabase


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def _redact_error(exc: Exception) -> str:
    msg = str(exc) or exc.__class__.__name__
    for marker in ("AIza", "Bearer ", "GEMINI_API_KEY", "whsec_"):
        if marker in msg:
            msg = msg.split(marker)[0] + "[REDACTED]"
    return msg[:1000]


class StaleFenceError(RuntimeError):
    """Raised when an expired worker attempts to renew or commit with a stale fencing token."""


class BackgroundJobManager:
    """Manages durable background jobs stored in SQLite (`background_jobs`)."""

    def __init__(self, db: ConversationDatabase) -> None:
        self.db = db
        self._lock = threading.Lock()
        self.recover_interrupted_jobs()

    def recover_interrupted_jobs(self) -> int:
        """Mark any jobs left in `running` from a crashed process as `failed` (or `dead_letter` if exhausted)."""
        now = _now_iso()
        with self.db._connect() as conn:
            cur1 = conn.execute(
                """
                UPDATE background_jobs
                SET status = CASE WHEN attempts >= max_attempts THEN 'dead_letter' ELSE 'failed' END,
                    error_message = CASE
                        WHEN error_message = '' THEN 'Interrupted by process restart'
                        ELSE error_message
                    END,
                    worker_id = '',
                    lease_expires_at = '',
                    updated_at = ?
                WHERE status = 'running'
                """,
                (now,),
            )
            conn.commit()
            return int(cur1.rowcount or 0)

    def recover_expired_leases(self, now_iso: str | None = None) -> int:
        """Reclaim jobs whose `lease_expires_at` has elapsed."""
        now_val = now_iso or _now_iso()
        with self.db._connect() as conn:
            cur = conn.execute(
                """
                UPDATE background_jobs
                SET status = CASE WHEN attempts >= max_attempts THEN 'dead_letter' ELSE 'failed' END,
                    error_message = CASE
                        WHEN error_message = '' THEN 'Worker lease expired'
                        ELSE error_message
                    END,
                    worker_id = '',
                    lease_expires_at = '',
                    updated_at = ?
                WHERE status = 'running' AND lease_expires_at != '' AND lease_expires_at <= ?
                """,
                (now_val, now_val),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    @staticmethod
    def compute_backoff_seconds(attempts: int, base_seconds: int = 5, max_seconds: int = 300) -> int:
        exp = max(0, int(attempts) - 1)
        return min(max_seconds, base_seconds * (2 ** exp))

    def submit_job(
        self,
        job_type: str,
        owner_id: str,
        payload: dict[str, Any] | None = None,
        tenant_id: str = "",
        idempotency_key: str = "",
        max_attempts: int = 3,
        correlation_id: str = "",
    ) -> tuple[dict[str, Any], bool]:
        if not owner_id:
            raise ValueError("owner_id is required for background jobs")

        now = _now_iso()
        payload_json = json.dumps(payload or {}, ensure_ascii=False)

        with self._lock:
            with self.db._connect() as conn:
                if idempotency_key:
                    existing = conn.execute(
                        """
                        SELECT * FROM background_jobs
                        WHERE owner_id = ? AND job_type = ? AND idempotency_key = ?
                          AND status IN ('pending', 'running', 'completed')
                        ORDER BY created_at DESC LIMIT 1
                        """,
                        (owner_id, job_type, idempotency_key),
                    ).fetchone()
                    if existing is not None:
                        return self._row_to_dict(existing), False

                job_id = f"job-{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO background_jobs (
                        id, job_type, owner_id, tenant_id, idempotency_key,
                        status, payload_json, result_json, error_message,
                        attempts, max_attempts, correlation_id,
                        worker_id, lease_expires_at, next_retry_at, fencing_token,
                        created_at, updated_at, started_at, completed_at
                    )
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, '{}', '', 0, ?, ?, '', '', '', 0, ?, ?, '', '')
                    """,
                    (
                        job_id,
                        job_type,
                        owner_id,
                        tenant_id or owner_id,
                        idempotency_key,
                        payload_json,
                        max(1, int(max_attempts)),
                        correlation_id,
                        now,
                        now,
                    ),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM background_jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
                return self._row_to_dict(row), True

    def get_job(
        self,
        job_id: str,
        owner_id: str,
        tenant_id: str = "",
    ) -> dict[str, Any] | None:
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM background_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        if row["owner_id"] != owner_id:
            raise PermissionError("Not authorized to access this background job")
        if tenant_id and row["tenant_id"] and row["tenant_id"] != tenant_id:
            raise PermissionError("Not authorized to access this tenant background job")
        return self._row_to_dict(row)

    def list_jobs(
        self,
        owner_id: str,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with self.db._connect() as conn:
            if status:
                rows = conn.execute(
                    """
                    SELECT * FROM background_jobs
                    WHERE owner_id = ? AND status = ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (owner_id, status, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM background_jobs
                    WHERE owner_id = ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (owner_id, max(1, int(limit))),
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def claim_job_with_lease(
        self,
        job_id: str,
        owner_id: str,
        worker_id: str,
        lease_seconds: int = 30,
        tenant_id: str = "",
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        """Atomically claim a job with a worker lease and incremented fencing token."""
        cur_dt = now_dt or _now_utc()
        now = cur_dt.isoformat()
        lease_exp = (cur_dt + timedelta(seconds=max(5, int(lease_seconds)))).isoformat()

        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                """
                UPDATE background_jobs
                SET status = 'running',
                    attempts = attempts + 1,
                    worker_id = ?,
                    lease_expires_at = ?,
                    fencing_token = fencing_token + 1,
                    started_at = ?,
                    updated_at = ?,
                    error_message = ''
                WHERE id = ?
                  AND owner_id = ?
                  AND (? = '' OR tenant_id = '' OR tenant_id = ?)
                  AND (
                    (status IN ('pending', 'failed') AND attempts < max_attempts AND (next_retry_at = '' OR next_retry_at <= ?))
                    OR (status = 'running' AND lease_expires_at != '' AND lease_expires_at <= ?)
                  )
                """,
                (worker_id, lease_exp, now, now, job_id, owner_id, tenant_id, tenant_id, now, now),
            )
            conn.commit()

        if cur.rowcount != 1:
            latest = self.get_job(job_id, owner_id, tenant_id=tenant_id)
            if latest is None:
                raise LookupError(f"Job not found: {job_id}")
            if latest["status"] == "completed":
                return latest
            if latest["status"] == "dead_letter" or latest["attempts"] >= latest["max_attempts"]:
                raise RuntimeError(f"Job {job_id} exceeded max_attempts ({latest['max_attempts']})")
            if latest["status"] == "running":
                raise RuntimeError(f"Job {job_id} is already running")
            raise RuntimeError(f"Job {job_id} could not be claimed (backoff or state)")

        return self.get_job(job_id, owner_id, tenant_id=tenant_id) or {}

    def renew_lease(
        self,
        job_id: str,
        worker_id: str,
        fencing_token: int,
        lease_seconds: int = 30,
        now_dt: datetime | None = None,
    ) -> str:
        """Renew lease only if `worker_id` and `fencing_token` still match."""
        cur_dt = now_dt or _now_utc()
        new_exp = (cur_dt + timedelta(seconds=max(5, int(lease_seconds)))).isoformat()
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                """
                UPDATE background_jobs
                SET lease_expires_at = ?, updated_at = ?
                WHERE id = ? AND worker_id = ? AND fencing_token = ? AND status = 'running'
                """,
                (new_exp, cur_dt.isoformat(), job_id, worker_id, fencing_token),
            )
            conn.commit()
        if cur.rowcount != 1:
            raise StaleFenceError(f"Stale worker/fencing_token for job {job_id}")
        return new_exp

    def complete_fenced_job(
        self,
        job_id: str,
        owner_id: str,
        worker_id: str,
        fencing_token: int,
        result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Commit job completion ONLY if `worker_id` and `fencing_token` are still authoritative."""
        done_at = _now_iso()
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                """
                UPDATE background_jobs
                SET status = 'completed',
                    result_json = ?,
                    error_message = '',
                    lease_expires_at = '',
                    completed_at = ?,
                    updated_at = ?
                WHERE id = ? AND owner_id = ? AND worker_id = ? AND fencing_token = ? AND status = 'running'
                """,
                (
                    json.dumps(result or {}, ensure_ascii=False),
                    done_at,
                    done_at,
                    job_id,
                    owner_id,
                    worker_id,
                    fencing_token,
                ),
            )
            conn.commit()
        if cur.rowcount != 1:
            raise StaleFenceError(f"Stale worker/fencing_token cannot complete job {job_id}")
        return self.get_job(job_id, owner_id) or {}

    def fail_fenced_job(
        self,
        job_id: str,
        owner_id: str,
        worker_id: str,
        fencing_token: int,
        exc: Exception,
        backoff_base_seconds: int = 5,
    ) -> dict[str, Any]:
        """Record failure with exponential backoff or move to `dead_letter` if retries exhausted."""
        err_dt = _now_utc()
        err_at = err_dt.isoformat()
        job = self.get_job(job_id, owner_id)
        if job is None:
            raise LookupError(f"Job not found: {job_id}")
        exhausted = job["attempts"] >= job["max_attempts"]
        new_status = "dead_letter" if exhausted else "failed"
        next_retry = (
            ""
            if exhausted
            else (
                err_dt
                + timedelta(
                    seconds=self.compute_backoff_seconds(job["attempts"], base_seconds=backoff_base_seconds)
                )
            ).isoformat()
        )
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                """
                UPDATE background_jobs
                SET status = ?,
                    error_message = ?,
                    lease_expires_at = '',
                    next_retry_at = ?,
                    updated_at = ?
                WHERE id = ? AND owner_id = ? AND worker_id = ? AND fencing_token = ? AND status = 'running'
                """,
                (new_status, _redact_error(exc), next_retry, err_at, job_id, owner_id, worker_id, fencing_token),
            )
            conn.commit()
        if cur.rowcount != 1:
            raise StaleFenceError(f"Stale worker/fencing_token cannot fail job {job_id}")
        return self.get_job(job_id, owner_id) or {}

    def retry_dead_letter(self, job_id: str) -> dict[str, Any]:
        """Admin-only reset of a `dead_letter` job back to `pending`."""
        now = _now_iso()
        with self.db._connect() as conn:
            cur = conn.execute(
                """
                UPDATE background_jobs
                SET status = 'pending',
                    attempts = 0,
                    next_retry_at = '',
                    lease_expires_at = '',
                    worker_id = '',
                    error_message = '',
                    updated_at = ?
                WHERE id = ? AND status = 'dead_letter'
                """,
                (now, job_id),
            )
            conn.commit()
            if cur.rowcount != 1:
                raise LookupError(f"Dead-letter job not found: {job_id}")
            row = conn.execute("SELECT * FROM background_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_dict(row)

    def run_job(
        self,
        job_id: str,
        owner_id: str,
        handler_fn: Callable[[dict[str, Any]], dict[str, Any]],
        tenant_id: str = "",
        worker_id: str = "inline-worker",
        lease_seconds: int = 60,
        ignore_backoff: bool = True,
    ) -> dict[str, Any]:
        """Atomically claim and execute a pending or failed job with lease & fencing token."""
        job = self.get_job(job_id, owner_id, tenant_id=tenant_id)
        if job is None:
            raise LookupError(f"Job not found: {job_id}")
        if job["status"] == "completed":
            return job

        if ignore_backoff and job.get("next_retry_at"):
            with self.db._connect() as conn:
                conn.execute("UPDATE background_jobs SET next_retry_at = '' WHERE id = ?", (job_id,))
                conn.commit()

        claimed = self.claim_job_with_lease(
            job_id=job_id,
            owner_id=owner_id,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            tenant_id=tenant_id,
        )
        if claimed["status"] == "completed":
            return claimed
        token = int(claimed["fencing_token"])

        try:
            result = handler_fn(claimed["payload"])
            return self.complete_fenced_job(
                job_id=job_id,
                owner_id=owner_id,
                worker_id=worker_id,
                fencing_token=token,
                result=result,
            )
        except Exception as exc:
            return self.fail_fenced_job(
                job_id=job_id,
                owner_id=owner_id,
                worker_id=worker_id,
                fencing_token=token,
                exc=exc,
            )

    def submit_and_run_async(
        self,
        job_type: str,
        owner_id: str,
        handler_fn: Callable[[dict[str, Any]], dict[str, Any]],
        payload: dict[str, Any] | None = None,
        tenant_id: str = "",
        idempotency_key: str = "",
        max_attempts: int = 3,
    ) -> tuple[dict[str, Any], bool]:
        job, created = self.submit_job(
            job_type=job_type,
            owner_id=owner_id,
            payload=payload,
            tenant_id=tenant_id,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
        )
        if created or job["status"] == "pending":
            worker = threading.Thread(
                target=self.run_job,
                args=(job["id"], owner_id, handler_fn),
                daemon=True,
                name=f"tattva-job-{job['id']}",
            )
            worker.start()
        return job, created

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        keys = row.keys()
        return {
            "id": row["id"],
            "job_type": row["job_type"],
            "owner_id": row["owner_id"],
            "tenant_id": row["tenant_id"],
            "idempotency_key": row["idempotency_key"],
            "status": row["status"],
            "payload": json.loads(row["payload_json"] or "{}"),
            "result": json.loads(row["result_json"] or "{}"),
            "error_message": row["error_message"] or "",
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "correlation_id": row["correlation_id"] if "correlation_id" in keys else "",
            "worker_id": row["worker_id"] if "worker_id" in keys else "",
            "lease_expires_at": row["lease_expires_at"] if "lease_expires_at" in keys else "",
            "next_retry_at": row["next_retry_at"] if "next_retry_at" in keys else "",
            "fencing_token": int(row["fencing_token"]) if "fencing_token" in keys else 0,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "started_at": row["started_at"] or "",
            "completed_at": row["completed_at"] or "",
        }
