"""
Action & Workflow Intelligence Engine for Tattva (Phase J + Security Hardening).

Converts situations and procedures into structured multi-step workflows
with strict user_id ownership enforcement, deduplication per situation,
human-approval checkpoints, and an audit trail.
"""

import json
import uuid
from datetime import datetime, timezone

from config import Config
from src.database import ConversationDatabase
from src.situation_engine import SituationState


class WorkflowEngine:
    """Manages multi-step citizen action plans and approval audit trails."""

    def __init__(self, db: ConversationDatabase) -> None:
        self.db = db

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _log_audit(
        self, user_id: str, action: str, resource_type: str, resource_id: str, details: dict
    ) -> None:
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (user_id, action, resource_type, resource_id, json.dumps(details), self._now_iso()),
            )

    def create_workflow(
        self,
        user_id: str,
        title: str,
        steps: list[dict],
        situation_id: str = "",
    ) -> str:
        wf_id = str(uuid.uuid4())
        now = self._now_iso()
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO workflows (id, user_id, situation_id, title, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'active', ?, ?);
                """,
                (wf_id, user_id, situation_id, title, now, now),
            )
            for idx, step in enumerate(steps, start=1):
                task_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO workflow_tasks
                    (id, workflow_id, step_order, title, description, priority, due_date, dependencies_json, status, requires_approval, approved_by_user, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, 0, ?);
                    """,
                    (
                        task_id,
                        wf_id,
                        idx,
                        step["title"],
                        step.get("description", ""),
                        step.get("priority", "medium"),
                        step.get("due_date", ""),
                        json.dumps(step.get("dependencies", [])),
                        1 if step.get("requires_approval", False) else 0,
                        now,
                    ),
                )
        self._log_audit(user_id, "create_workflow", "workflow", wf_id, {"title": title, "steps": len(steps)})
        return wf_id

    def create_from_situation(
        self, user_id: str, state: SituationState, suggested_steps: list[str]
    ) -> str:
        # Prevent duplicate active workflows for the same situation_id or title
        with self.db._connect() as conn:
            if state.situation_id:
                existing = conn.execute(
                    "SELECT id FROM workflows WHERE user_id = ? AND situation_id = ? AND status = 'active';",
                    (user_id, state.situation_id),
                ).fetchone()
                if existing:
                    return existing["id"]

        step_dicts = []
        for s in suggested_steps:
            is_consequential = any(w in s.lower() for w in ("submit", "pay", "fee"))
            step_dicts.append(
                {
                    "title": s,
                    "priority": "high" if state.urgency == "high" else "medium",
                    "due_date": ", ".join(state.deadlines),
                    "requires_approval": is_consequential,
                }
            )
        return self.create_workflow(
            user_id=user_id,
            title=f"{state.title} Action Plan",
            steps=step_dicts,
            situation_id=state.situation_id,
        )

    def list_workflows(self, user_id: str) -> list[dict]:
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workflows WHERE user_id = ? ORDER BY updated_at DESC;",
                (user_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_tasks(
        self, workflow_id: str, user_id: str = Config.DEFAULT_USER_ID
    ) -> list[dict]:
        with self.db._connect() as conn:
            wf = conn.execute(
                "SELECT user_id FROM workflows WHERE id = ?;", (workflow_id,)
            ).fetchone()
            if wf is not None and wf["user_id"] != user_id:
                raise PermissionError("Access denied: workflow belongs to a different user.")
            rows = conn.execute(
                "SELECT * FROM workflow_tasks WHERE workflow_id = ? ORDER BY step_order ASC;",
                (workflow_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def _get_owned_task(self, conn, user_id: str, task_id: str):
        row = conn.execute(
            """
            SELECT wt.*, w.user_id AS owner_id
            FROM workflow_tasks wt
            JOIN workflows w ON wt.workflow_id = w.id
            WHERE wt.id = ?;
            """,
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        if row["owner_id"] != user_id:
            raise PermissionError("Access denied: task belongs to a different user.")
        return row

    def update_task_status(self, user_id: str, task_id: str, status: str) -> None:
        if status not in ("pending", "in_progress", "completed", "skipped"):
            raise ValueError(f"Invalid task status: {status}")
        now = self._now_iso()
        with self.db._connect() as conn:
            task = self._get_owned_task(conn, user_id, task_id)
            if not task:
                raise LookupError(f"Task {task_id} not found")
            if status in ("in_progress", "completed"):
                deps = json.loads(task["dependencies_json"] or "[]")
                if deps:
                    all_tasks = conn.execute(
                        "SELECT id, title, step_order, status FROM workflow_tasks WHERE workflow_id = ?",
                        (task["workflow_id"],),
                    ).fetchall()
                    by_id = {t["id"]: t["status"] for t in all_tasks}
                    by_title = {t["title"]: t["status"] for t in all_tasks}
                    by_order = {str(t["step_order"]): t["status"] for t in all_tasks}
                    for dep in deps:
                        dep_key = str(dep)
                        dep_status = by_id.get(dep_key) or by_title.get(dep_key) or by_order.get(dep_key)
                        if dep_status != "completed":
                            raise RuntimeError(
                                f"Dependency '{dep_key}' must be completed before task '{task['title']}' can become '{status}'."
                            )
            if status == "completed" and task["requires_approval"] and not task["approved_by_user"]:
                raise PermissionError(
                    "This consequential step requires explicit user approval before marking completed."
                )
            conn.execute(
                "UPDATE workflow_tasks SET status = ?, updated_at = ? WHERE id = ?;",
                (status, now, task_id),
            )
            conn.commit()
        self._log_audit(user_id, "update_task_status", "workflow_task", task_id, {"status": status})

    def approve_task(self, user_id: str, task_id: str) -> None:
        now = self._now_iso()
        with self.db._connect() as conn:
            task = self._get_owned_task(conn, user_id, task_id)
            if not task:
                raise LookupError(f"Task {task_id} not found")
            conn.execute(
                "UPDATE workflow_tasks SET approved_by_user = 1, updated_at = ? WHERE id = ?;",
                (now, task_id),
            )
            conn.commit()
        self._log_audit(user_id, "approve_task", "workflow_task", task_id, {"approved": True})
