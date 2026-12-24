"""
Persistent Scheduler & Background Worker for TATTVA (Phase 10).

Managed via FastAPI lifespan with graceful shutdown:
- Recovers expired worker leases
- Claims and executes due scheduled actions across owners (preserving per-action owner/tenant isolation)
- Converts user-timezone scheduled times to UTC internally
- Records scheduler heartbeat in `scheduler_state`
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from src.action_engine import ActionEngine
from src.database import ConversationDatabase
from src.jobs import BackgroundJobManager


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def normalize_schedule_to_utc(scheduled_for: str, user_timezone: str = "UTC") -> str:
    """Convert a local/ISO timestamp into a UTC ISO-8601 string."""
    raw = (scheduled_for or "").strip()
    if not raw:
        return ""
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        try:
            tz = ZoneInfo(user_timezone or "UTC")
        except Exception:
            tz = timezone.utc
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc).isoformat()


class TattvaSchedulerWorker:
    """In-process persistent scheduler & lease-recovery worker."""

    def __init__(
        self,
        db: ConversationDatabase,
        jobs: BackgroundJobManager | None = None,
        action_engine: ActionEngine | None = None,
        poll_interval_seconds: float = 10.0,
    ) -> None:
        self.db = db
        self.jobs = jobs or BackgroundJobManager(db)
        self.actions = action_engine or ActionEngine(db=db, job_manager=self.jobs)
        self.poll_interval_seconds = max(0.5, float(poll_interval_seconds))
        self.worker_id = f"worker-{uuid.uuid4().hex[:8]}"
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name=f"tattva-scheduler-{self.worker_id}",
        )
        self._thread.start()
        self._record_heartbeat(status="running", due_claimed_count=0, last_error="")

    def stop(self, timeout_seconds: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_seconds)
        self._record_heartbeat(status="stopped", due_claimed_count=0, last_error="")

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_tick()
            except Exception as exc:
                self._record_heartbeat(status="error", due_claimed_count=0, last_error=str(exc)[:500])
            self._stop_event.wait(self.poll_interval_seconds)

    def run_tick(self, now_iso: str | None = None) -> dict[str, Any]:
        """Execute one deterministic scheduler & lease-recovery tick."""
        now_val = now_iso or _now_utc().isoformat()
        expired_leases = self.jobs.recover_expired_leases(now_iso=now_val)

        # Find owners with due scheduled actions (missed-schedule recovery included)
        with self.db._connect() as conn:
            owner_rows = conn.execute(
                """
                SELECT DISTINCT owner_id, tenant_id FROM action_requests
                WHERE execution_status = 'scheduled'
                  AND approval_status IN ('approved', 'not_required')
                  AND scheduled_for != ''
                  AND scheduled_for <= ?
                """,
                (now_val,),
            ).fetchall()

        executed_count = 0
        for row in owner_rows:
            executed = self.actions.run_due_scheduled_actions(
                owner_id=row["owner_id"],
                tenant_id=row["tenant_id"] or "",
                now_iso=now_val,
                correlation_id=f"sched-{self.worker_id}",
            )
            executed_count += len(executed)

        self._record_heartbeat(
            status="running" if self.is_running() else "idle",
            due_claimed_count=executed_count,
            last_error="",
        )
        return {
            "worker_id": self.worker_id,
            "expired_leases_recovered": expired_leases,
            "due_actions_executed": executed_count,
            "tick_at": now_val,
        }

    def _record_heartbeat(self, status: str, due_claimed_count: int, last_error: str) -> None:
        now = _now_utc().isoformat()
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO scheduler_state (id, last_tick_at, status, last_error, due_claimed_count, updated_at)
                VALUES ('primary', ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    last_tick_at = excluded.last_tick_at,
                    status = excluded.status,
                    last_error = excluded.last_error,
                    due_claimed_count = excluded.due_claimed_count,
                    updated_at = excluded.updated_at;
                """,
                (now, status, last_error, int(due_claimed_count), now),
            )
            conn.commit()

    def get_status(self) -> dict[str, Any]:
        with self.db._connect() as conn:
            row = conn.execute("SELECT * FROM scheduler_state WHERE id = 'primary'").fetchone()
        state = dict(row) if row else {
            "id": "primary",
            "last_tick_at": "",
            "status": "idle",
            "last_error": "",
            "due_claimed_count": 0,
            "updated_at": "",
        }
        state["worker_id"] = self.worker_id
        state["thread_alive"] = self.is_running()
        return state
