"""
Action Registry, Parameter-Bound Approval Engine, and Reliable Execution Engine
for TATTVA (Phase 8).

Operating loop:
UNDERSTAND -> IDENTIFY -> RECOMMEND -> APPROVE -> EXECUTE -> TRACK -> LEARN.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from src.audit import sanitize_audit_json
from src.autonomy_engine import AutonomyEngine
from src.database import ConversationDatabase
from src.jobs import BackgroundJobManager
from src.memory_manager import MemoryManager
from src.workflow_engine import WorkflowEngine


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def compute_params_hash(parameters: dict[str, Any]) -> str:
    canonical = json.dumps(parameters or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ActionSpec:
    action_type: str
    category: str
    description: str
    risk_level: int  # 0=Read-only, 1=Reversible internal, 2=Consequential recoverable, 3=High-impact/external
    approval_policy: str  # "none" | "policy_or_explicit" | "explicit_required"
    idempotency_semantics: str  # "naturally_idempotent" | "durable_key" | "check_external_state" | "non_retryable"
    timeout_seconds: int
    max_retries: int
    reversible: bool
    required_params: tuple[str, ...]
    data_shared: tuple[str, ...]
    compensation_strategy: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


ACTION_REGISTRY: dict[str, ActionSpec] = {
    "retrieve_summary": ActionSpec(
        action_type="retrieve_summary",
        category="information_gathering",
        description="Summarize owned situations, memories, or documents without mutating state.",
        risk_level=0,
        approval_policy="none",
        idempotency_semantics="naturally_idempotent",
        timeout_seconds=10,
        max_retries=2,
        reversible=True,
        required_params=("topic",),
        data_shared=(),
        compensation_strategy="Read-only; no state mutation to compensate.",
    ),
    "create_personal_task": ActionSpec(
        action_type="create_personal_task",
        category="task_creation",
        description="Create a structured personal workflow task with optional due date.",
        risk_level=1,
        approval_policy="policy_or_explicit",
        idempotency_semantics="durable_key",
        timeout_seconds=15,
        max_retries=2,
        reversible=True,
        required_params=("title",),
        data_shared=("Internal user workflow store",),
        compensation_strategy="Cancel or delete the created workflow/task.",
    ),
    "create_document_checklist": ActionSpec(
        action_type="create_document_checklist",
        category="document_preparation",
        description="Prepare a structured document checklist draft saved as a personal memory/draft.",
        risk_level=1,
        approval_policy="policy_or_explicit",
        idempotency_semantics="durable_key",
        timeout_seconds=15,
        max_retries=2,
        reversible=True,
        required_params=("title", "items"),
        data_shared=("Internal governed memory store",),
        compensation_strategy="Delete the created draft memory.",
    ),
    "schedule_reminder": ActionSpec(
        action_type="schedule_reminder",
        category="reminders",
        description="Schedule an in-app deadline reminder notification.",
        risk_level=2,
        approval_policy="explicit_required",
        idempotency_semantics="durable_key",
        timeout_seconds=15,
        max_retries=2,
        reversible=True,
        required_params=("title", "message"),
        data_shared=("Internal notification store",),
        compensation_strategy="Dismiss or cancel the scheduled notification.",
    ),
    "transition_workflow_state": ActionSpec(
        action_type="transition_workflow_state",
        category="workflow_transitions",
        description="Approve or reject an existing pending workflow.",
        risk_level=2,
        approval_policy="explicit_required",
        idempotency_semantics="durable_key",
        timeout_seconds=15,
        max_retries=1,
        reversible=False,
        required_params=("workflow_id", "decision"),
        data_shared=("Internal workflow & audit store",),
        compensation_strategy="Log a compensating audit event and create follow-up workflow.",
    ),
    "prepare_external_dispatch": ActionSpec(
        action_type="prepare_external_dispatch",
        category="external_api_operations",
        description="High-impact external dispatch (requires explicit authorization & configured provider; never fabricated).",
        risk_level=3,
        approval_policy="explicit_required",
        idempotency_semantics="non_retryable",
        timeout_seconds=20,
        max_retries=0,
        reversible=False,
        required_params=("recipient", "subject", "body"),
        data_shared=("External recipient", "Message payload"),
        compensation_strategy="Non-retryable; requires manual reconciliation if external outcome is uncertain.",
    ),
    "webhook_dispatch": ActionSpec(
        action_type="webhook_dispatch",
        category="external_api_operations",
        description="Send an HMAC-SHA256 signed payload to an authenticated HTTPS webhook connector.",
        risk_level=3,
        approval_policy="explicit_required",
        idempotency_semantics="non_retryable",
        timeout_seconds=15,
        max_retries=0,
        reversible=False,
        required_params=("connector_id", "payload"),
        data_shared=("Configured HTTPS webhook endpoint", "Signed JSON payload"),
        compensation_strategy="Non-retryable; verify delivery via external_ref or reconcile manually.",
    ),
}


class ActionEngine:
    """Manages validated action proposals, parameter-bound approvals, and durable execution."""

    def __init__(
        self,
        db: ConversationDatabase,
        job_manager: BackgroundJobManager | None = None,
    ) -> None:
        self.db = db
        self.jobs = job_manager or BackgroundJobManager(db)
        self.workflows = WorkflowEngine(db)
        self.memory = MemoryManager(db)
        self.autonomy = AutonomyEngine(db)

    def list_registry(self) -> list[dict[str, Any]]:
        return [spec.to_dict() for spec in ACTION_REGISTRY.values()]

    def _audit(
        self,
        user_id: str,
        action: str,
        resource_id: str,
        details: dict[str, Any],
        correlation_id: str = "",
    ) -> None:
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details_json, correlation_id, created_at)
                VALUES (?, ?, 'action_request', ?, ?, ?, ?)
                """,
                (user_id, action, resource_id, sanitize_audit_json(details), correlation_id, _now_iso()),
            )
            conn.commit()

    def _validate_spec_and_params(self, action_type: str, parameters: dict[str, Any]) -> ActionSpec:
        spec = ACTION_REGISTRY.get(action_type)
        if spec is None:
            raise ValueError(f"Unsupported action_type '{action_type}'.")
        if not isinstance(parameters, dict):
            raise ValueError("Action parameters must be a JSON object.")
        for req in spec.required_params:
            val = parameters.get(req)
            if val is None or (isinstance(val, str) and not val.strip()):
                raise ValueError(f"Missing required parameter '{req}' for '{action_type}'.")
        return spec

    def propose_action(
        self,
        owner_id: str,
        action_type: str,
        title: str,
        parameters: dict[str, Any],
        tenant_id: str = "",
        description: str = "",
        reason: str = "",
        evidence: list[str] | None = None,
        scheduled_for: str = "",
        approval_ttl_hours: int = 24,
        require_approval_override: bool | None = None,
        recommendation_id: str = "",
    ) -> dict[str, Any]:
        if not owner_id:
            raise PermissionError("Authentication required")
        spec = self._validate_spec_and_params(action_type, parameters)
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Action title cannot be empty.")

        autonomy_policy_id = ""
        needs_approval = spec.risk_level >= 1
        if spec.risk_level == 0:
            needs_approval = False
        if spec.risk_level <= 1:
            matched_pol = self.autonomy.find_active_policy(
                owner_id=owner_id,
                tenant_id=tenant_id,
                action_type=action_type,
                risk_level=spec.risk_level,
            )
            if matched_pol is not None:
                autonomy_policy_id = matched_pol["id"]
                needs_approval = False
        if require_approval_override is not None and spec.risk_level < 2:
            needs_approval = bool(require_approval_override)
        # Level 2 & 3 ALWAYS require explicit approval regardless of override or policy
        if spec.risk_level >= 2:
            needs_approval = True
            autonomy_policy_id = ""

        now_dt = _now_utc()
        now = now_dt.isoformat()
        expires_at = (now_dt + timedelta(hours=max(1, approval_ttl_hours))).isoformat()
        action_id = f"act-{uuid.uuid4().hex[:12]}"
        p_hash = compute_params_hash(parameters)
        approval_status = "pending" if needs_approval else "not_required"
        exec_status = "scheduled" if scheduled_for else "not_started"

        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO action_requests (
                    id, owner_id, tenant_id, action_type, risk_level, title,
                    description, reason, evidence_json, data_shared_json, reversible,
                    parameters_json, params_hash, approval_status, approved_by,
                    approved_at, approval_expires_at, execution_status, scheduled_for,
                    idempotency_key, job_id, result_json, error_message,
                    recommendation_id, autonomy_policy_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?, '', '', '{}', '', ?, ?, ?, ?)
                """,
                (
                    action_id,
                    owner_id,
                    tenant_id or f"tenant-{owner_id}",
                    action_type,
                    spec.risk_level,
                    clean_title,
                    description or spec.description,
                    reason,
                    json.dumps(evidence or [], ensure_ascii=False),
                    json.dumps(list(spec.data_shared), ensure_ascii=False),
                    1 if spec.reversible else 0,
                    json.dumps(parameters, ensure_ascii=False),
                    p_hash,
                    approval_status,
                    expires_at,
                    exec_status,
                    scheduled_for,
                    recommendation_id.strip(),
                    autonomy_policy_id,
                    now,
                    now,
                ),
            )
            conn.commit()

        self._audit(
            owner_id,
            "propose_action",
            action_id,
            {"action_type": action_type, "risk_level": spec.risk_level, "params_hash": p_hash},
        )
        return self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)

    def get_action(self, action_id: str, owner_id: str, tenant_id: str = "") -> dict[str, Any]:
        if not owner_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            row = conn.execute("SELECT * FROM action_requests WHERE id = ?", (action_id,)).fetchone()
        if row is None:
            raise LookupError(f"Action {action_id} not found")
        if row["owner_id"] != owner_id:
            raise PermissionError("Not authorized to access this action")
        if tenant_id and row["tenant_id"] and row["tenant_id"] != tenant_id:
            raise PermissionError("Not authorized to access this tenant action")
        return self._row_to_dict(row)

    def list_actions(self, owner_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        if not owner_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            if tenant_id:
                rows = conn.execute(
                    """
                    SELECT * FROM action_requests
                    WHERE owner_id = ? AND (tenant_id = '' OR tenant_id = ?)
                    ORDER BY created_at DESC
                    """,
                    (owner_id, tenant_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM action_requests WHERE owner_id = ? ORDER BY created_at DESC",
                    (owner_id,),
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_parameters(
        self,
        action_id: str,
        owner_id: str,
        new_parameters: dict[str, Any],
        tenant_id: str = "",
    ) -> dict[str, Any]:
        """Update action parameters and invalidate any prior approval (parameter binding)."""
        act = self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)
        if act["execution_status"] in ("running", "completed"):
            raise RuntimeError("Cannot modify parameters after execution has started or completed.")
        spec = self._validate_spec_and_params(act["action_type"], new_parameters)
        new_hash = compute_params_hash(new_parameters)
        now = _now_iso()
        new_approval_status = "pending" if spec.risk_level >= 1 else "not_required"
        with self.db._connect() as conn:
            conn.execute(
                """
                UPDATE action_requests
                SET parameters_json = ?,
                    params_hash = ?,
                    approval_status = ?,
                    approved_by = '',
                    approved_at = '',
                    updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (
                    json.dumps(new_parameters, ensure_ascii=False),
                    new_hash,
                    new_approval_status,
                    now,
                    action_id,
                    owner_id,
                ),
            )
            conn.commit()
        self._audit(owner_id, "update_action_parameters", action_id, {"new_params_hash": new_hash})
        return self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)

    def decide_approval(
        self,
        action_id: str,
        owner_id: str,
        decision: str,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        if decision not in ("approve", "reject", "cancel", "revoke"):
            raise ValueError("Decision must be approve, reject, cancel, or revoke.")
        act = self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)

        if decision == "approve":
            if act["approval_status"] == "approved":
                raise PermissionError("Action is already approved (replay blocked).")
            if act["approval_status"] in ("rejected", "cancelled", "expired"):
                raise PermissionError(f"Cannot approve action in '{act['approval_status']}' state.")
            exp = act.get("approval_expires_at", "")
            if exp and datetime.fromisoformat(exp) <= _now_utc():
                with self.db._connect() as conn:
                    conn.execute(
                        "UPDATE action_requests SET approval_status = 'expired', updated_at = ? WHERE id = ?",
                        (_now_iso(), action_id),
                    )
                    conn.commit()
                raise PermissionError("Approval request has expired.")

            now = _now_iso()
            with self.db._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE action_requests
                    SET approval_status = 'approved',
                        approved_by = ?,
                        approved_at = ?,
                        updated_at = ?
                    WHERE id = ? AND owner_id = ? AND approval_status = 'pending'
                    """,
                    (owner_id, now, now, action_id, owner_id),
                )
                conn.commit()
            if cur.rowcount != 1:
                raise PermissionError("Approval state changed concurrently.")
        elif decision == "revoke":
            if act["execution_status"] in ("running", "completed"):
                raise RuntimeError("Cannot revoke approval once execution has started or completed.")
            with self.db._connect() as conn:
                conn.execute(
                    """
                    UPDATE action_requests
                    SET approval_status = 'revoked',
                        approved_by = '',
                        approved_at = '',
                        updated_at = ?
                    WHERE id = ? AND owner_id = ?
                    """,
                    (_now_iso(), action_id, owner_id),
                )
                conn.commit()
        else:
            target_status = "rejected" if decision == "reject" else "cancelled"
            if act["execution_status"] in ("running", "completed"):
                raise RuntimeError(f"Cannot {decision} an action that is already {act['execution_status']}.")
            with self.db._connect() as conn:
                conn.execute(
                    "UPDATE action_requests SET approval_status = ?, updated_at = ? WHERE id = ? AND owner_id = ?",
                    (target_status, _now_iso(), action_id, owner_id),
                )
                conn.commit()

        self._audit(owner_id, f"approval_{decision}", action_id, {"params_hash": act["params_hash"]})
        return self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)

    def execute_action(
        self,
        action_id: str,
        owner_id: str,
        tenant_id: str = "",
        simulate_uncertain: bool = False,
        correlation_id: str = "",
    ) -> dict[str, Any]:
        """Execute an authorized, parameter-verified action via durable `BackgroundJobManager`."""
        act = self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)
        spec = ACTION_REGISTRY[act["action_type"]]

        if act["approval_status"] not in ("approved", "not_required"):
            raise PermissionError(
                f"Execution blocked: approval_status is '{act['approval_status']}'."
            )
        if compute_params_hash(act["parameters"]) != act["params_hash"]:
            raise PermissionError("Execution blocked: parameter integrity hash mismatch.")
        if act["execution_status"] == "completed":
            return act
        if act["execution_status"] in ("uncertain", "submitted") and spec.idempotency_semantics == "non_retryable":
            raise RuntimeError(
                f"Action is in '{act['execution_status']}' state and marked non-retryable without manual reconciliation."
            )

        # Governed Autonomy: check emergency kill switches & reserve atomic quota if policy-backed
        if act.get("autonomy_policy_id"):
            self.autonomy.reserve_quota_for_action(
                policy_id=act["autonomy_policy_id"],
                owner_id=owner_id,
                action_id=action_id,
            )
        elif act["approval_status"] == "not_required" and self.autonomy.is_kill_switch_active(owner_id):
            raise PermissionError("Autonomy emergency kill switch is active.")

        idem_key = f"exec:{action_id}:{act['params_hash']}"
        job, _ = self.jobs.submit_job(
            job_type=f"action_{act['action_type']}",
            owner_id=owner_id,
            payload={"action_id": action_id, "parameters": act["parameters"]},
            tenant_id=tenant_id,
            idempotency_key=idem_key,
            max_attempts=max(1, spec.max_retries + 1),
            correlation_id=correlation_id,
        )

        with self.db._connect() as conn:
            conn.execute(
                "UPDATE action_requests SET execution_status = 'running', job_id = ?, idempotency_key = ?, updated_at = ? WHERE id = ?",
                (job["id"], idem_key, _now_iso(), action_id),
            )
            conn.commit()

        def _handler(_payload: dict[str, Any]) -> dict[str, Any]:
            return self._run_handler(
                owner_id=owner_id,
                tenant_id=tenant_id,
                action_id=action_id,
                spec=spec,
                params=act["parameters"],
                simulate_uncertain=simulate_uncertain,
            )

        finished_job = self.jobs.run_job(
            job["id"], owner_id=owner_id, handler_fn=_handler, tenant_id=tenant_id
        )

        if finished_job["status"] == "completed":
            res = finished_job.get("result") or {}
            if res.get("uncertain"):
                final_exec = "uncertain"
            elif res.get("state") == "submitted":
                final_exec = "submitted"
            else:
                final_exec = "completed"
            with self.db._connect() as conn:
                conn.execute(
                    """
                    UPDATE action_requests
                    SET execution_status = ?, result_json = ?, error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        final_exec,
                        json.dumps(res, ensure_ascii=False),
                        res.get("warning", ""),
                        _now_iso(),
                        action_id,
                    ),
                )
                conn.commit()
        else:
            with self.db._connect() as conn:
                conn.execute(
                    """
                    UPDATE action_requests
                    SET execution_status = 'failed', error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (finished_job.get("error_message", "Execution failed"), _now_iso(), action_id),
                )
                conn.commit()

        self._audit(
            owner_id,
            "execute_action",
            action_id,
            {"job_id": job["id"], "job_status": finished_job["status"]},
            correlation_id=correlation_id,
        )
        return self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)

    def reconcile_action(
        self,
        action_id: str,
        owner_id: str,
        outcome: str,
        note: str = "",
        evidence_ref: str = "",
        tenant_id: str = "",
        correlation_id: str = "",
    ) -> dict[str, Any]:
        """
        Explicitly reconcile an `uncertain`, `submitted`, or `conflicted` action outcome.
        Requires a non-empty explanatory note, preserves prior receipt evidence, and logs
        distinct `manual_reconciliation` audit events.
        """
        if outcome not in ("confirmed_success", "confirmed_failure", "unresolved"):
            raise ValueError("Reconciliation outcome must be confirmed_success, confirmed_failure, or unresolved.")
        clean_note = (note or "").strip()
        if not clean_note:
            raise ValueError("An explanatory note is required for manual reconciliation.")

        act = self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)
        existing_rec = (act.get("result") or {}).get("reconciliation")
        if (
            existing_rec
            and existing_rec.get("outcome") == outcome
            and existing_rec.get("note") == clean_note
            and existing_rec.get("evidence_ref", "") == evidence_ref.strip()
        ):
            return act

        if act["execution_status"] not in ("uncertain", "submitted", "conflicted"):
            raise RuntimeError(
                f"Only 'uncertain', 'submitted', or 'conflicted' actions can be reconciled (current status: '{act['execution_status']}')."
            )

        if outcome == "confirmed_success":
            new_exec = "completed"
        elif outcome == "confirmed_failure":
            new_exec = "failed"
        else:
            new_exec = act["execution_status"] if act["execution_status"] == "conflicted" else "uncertain"

        res = dict(act.get("result") or {})
        rec_entry = {
            "outcome": outcome,
            "note": clean_note,
            "evidence_ref": evidence_ref.strip(),
            "reconciled_by": owner_id,
            "reconciled_at": _now_iso(),
            "evidence_kind": "manual_reconciliation",
        }
        res["reconciliation"] = rec_entry
        history = list(res.get("reconciliation_history") or [])
        history.append(rec_entry)
        res["reconciliation_history"] = history

        err_msg = act.get("error_message", "")
        if outcome == "confirmed_success":
            err_msg = ""
        elif outcome == "confirmed_failure":
            err_msg = clean_note

        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                UPDATE action_requests
                SET execution_status = ?, result_json = ?, error_message = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (new_exec, json.dumps(res, ensure_ascii=False), err_msg, _now_iso(), action_id, owner_id),
            )
            conn.commit()

        self._audit(
            owner_id,
            f"manual_reconciliation_{outcome}",
            action_id,
            {
                "note": clean_note,
                "evidence_ref": evidence_ref.strip(),
                "new_execution_status": new_exec,
                "had_prior_receipts": bool(res.get("receipts")),
            },
            correlation_id=correlation_id,
        )
        return self.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)

    def run_due_scheduled_actions(
        self,
        owner_id: str,
        tenant_id: str = "",
        now_iso: str | None = None,
        correlation_id: str = "",
    ) -> list[dict[str, Any]]:
        """
        Atomically claim and execute due `scheduled` actions that already have valid
        `approved` or `not_required` approval status.
        """
        if not owner_id:
            raise PermissionError("Authentication required")
        cutoff = now_iso or _now_iso()
        claimed_ids: list[str] = []

        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            due_rows = conn.execute(
                """
                SELECT id FROM action_requests
                WHERE owner_id = ?
                  AND (? = '' OR tenant_id = '' OR tenant_id = ?)
                  AND execution_status = 'scheduled'
                  AND approval_status IN ('approved', 'not_required')
                  AND scheduled_for != ''
                  AND scheduled_for <= ?
                ORDER BY scheduled_for ASC
                """,
                (owner_id, tenant_id, tenant_id, cutoff),
            ).fetchall()
            for row in due_rows:
                cur = conn.execute(
                    """
                    UPDATE action_requests
                    SET execution_status = 'running', updated_at = ?
                    WHERE id = ? AND owner_id = ? AND execution_status = 'scheduled'
                    """,
                    (_now_iso(), row["id"], owner_id),
                )
                if cur.rowcount == 1:
                    claimed_ids.append(row["id"])
            conn.commit()

        executed: list[dict[str, Any]] = []
        for aid in claimed_ids:
            executed.append(
                self.execute_action(
                    action_id=aid,
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                    correlation_id=correlation_id,
                )
            )
        return executed

    def _run_handler(
        self,
        owner_id: str,
        tenant_id: str,
        action_id: str,
        spec: ActionSpec,
        params: dict[str, Any],
        simulate_uncertain: bool = False,
    ) -> dict[str, Any]:
        atype = spec.action_type
        if atype == "retrieve_summary":
            mems = self.memory.search_memories(user_id=owner_id, query=str(params.get("topic", "")), tenant_id=tenant_id)
            return {"topic": params["topic"], "matching_memories": len(mems)}

        if atype == "create_personal_task":
            wf_id = self.workflows.create_workflow(
                user_id=owner_id,
                title=str(params["title"]),
                steps=[
                    {
                        "title": str(params["title"]),
                        "description": str(params.get("description", "")),
                        "due_date": str(params.get("due_date", "")),
                        "requires_approval": False,
                    }
                ],
            )
            return {"workflow_id": wf_id, "created": True}

        if atype == "create_document_checklist":
            items = params.get("items") or []
            content = f"Checklist — {params['title']}: " + "; ".join(str(x) for x in items)
            mem_id = self.memory.save_memory(
                user_id=owner_id,
                content=content,
                category="commitments",
                memory_type="explicit",
                source_type="user",
                source_ref=f"action:{action_id}",
                tenant_id=tenant_id,
            )
            return {"memory_id": mem_id, "item_count": len(items)}

        if atype == "schedule_reminder":
            nid = str(uuid.uuid4())
            with self.db._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO notifications (id, user_id, tenant_id, notif_type, title, message, due_date, is_read, status, dedup_key, action_id, created_at)
                    VALUES (?, ?, ?, 'action_reminder', ?, ?, ?, 0, 'unread', ?, ?, ?)
                    """,
                    (
                        nid,
                        owner_id,
                        tenant_id or f"tenant-{owner_id}",
                        str(params["title"]),
                        str(params["message"]),
                        str(params.get("due_date", "")),
                        f"act-rem:{action_id}",
                        action_id,
                        _now_iso(),
                    ),
                )
                conn.commit()
            return {"notification_id": nid, "scheduled": True}

        if atype == "transition_workflow_state":
            wf_id = str(params["workflow_id"])
            dec = str(params["decision"])
            if dec == "approve":
                ok = self.workflows.approve_workflow(wf_id, owner_id)
            elif dec == "reject":
                ok = self.workflows.reject_workflow(wf_id, owner_id)
            else:
                raise ValueError("Unsupported workflow transition decision.")
            if not ok:
                raise PermissionError("Workflow transition failed or unauthorized.")
            return {"workflow_id": wf_id, "decision": dec}

        if atype == "prepare_external_dispatch":
            if simulate_uncertain:
                return {
                    "uncertain": True,
                    "warning": "External provider timed out; delivery outcome is uncertain and requires manual verification.",
                }
            # No external email/SMS provider is configured in baseline; record honest boundary
            return {
                "uncertain": True,
                "warning": "No external dispatch provider is configured; payload was prepared but not sent externally.",
            }

        if atype == "webhook_dispatch":
            from src.services.connector_service import ConnectorService

            cs = ConnectorService(self.db)
            res = cs.dispatch_webhook(
                connector_id=str(params["connector_id"]),
                owner_id=owner_id,
                payload=dict(params.get("payload") or {}),
                idempotency_key=f"act:{action_id}",
                tenant_id=tenant_id,
            )
            if res["state"] == "uncertain":
                return {"uncertain": True, "warning": res["message"], **res}
            if res["state"] == "failed":
                raise RuntimeError(res["message"])
            return res

        raise ValueError(f"No handler registered for {atype}")

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        d = dict(row)
        for src_col, dst_key in (
            ("evidence_json", "evidence"),
            ("data_shared_json", "data_shared"),
            ("parameters_json", "parameters"),
            ("result_json", "result"),
        ):
            try:
                d[dst_key] = json.loads(d.get(src_col) or ("[]" if "json" in src_col and dst_key in ("evidence", "data_shared") else "{}"))
            except Exception:
                d[dst_key] = [] if dst_key in ("evidence", "data_shared") else {}
        d["reversible"] = bool(d.get("reversible", 1))
        return d
