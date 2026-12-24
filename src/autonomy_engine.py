"""
Governed Autonomy Engine for TATTVA (Phase 11).

Enforces:
- `max_risk_level <= 1` (Level 0 & Level 1 only; Level 2 & Level 3 ALWAYS require explicit approval)
- Explicit user confirmation on policy creation
- Atomic daily execution & spend quota reservation (`BEGIN IMMEDIATE` + `autonomy_quota_reservations`)
- Policy expiration, immediate revocation, and global / per-user emergency kill switches
- Full policy-change audit history
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from src.audit import sanitize_audit_json
from src.database import ConversationDatabase


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


class AutonomyEngine:
    """Manages scoped autonomy policies, atomic quotas, and emergency kill switches."""

    def __init__(self, db: ConversationDatabase) -> None:
        self.db = db

    def _audit(
        self,
        conn: Any,
        user_id: str,
        action: str,
        resource_id: str,
        details: dict[str, Any],
    ) -> None:
        conn.execute(
            """
            INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details_json, created_at)
            VALUES (?, ?, 'autonomy_policy', ?, ?, ?)
            """,
            (user_id, action, resource_id, sanitize_audit_json(details), _now_iso()),
        )

    def set_kill_switch(
        self,
        scope_key: str,
        enabled: bool,
        actor_id: str,
    ) -> dict[str, Any]:
        if scope_key != "global" and not scope_key.startswith("user:"):
            raise ValueError("scope_key must be 'global' or 'user:<user_id>'.")
        now = _now_iso()
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO autonomy_kill_switch (scope_key, enabled, updated_by, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET
                    enabled = excluded.enabled,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (scope_key, 1 if enabled else 0, actor_id, now),
            )
            self._audit(
                conn,
                actor_id,
                "autonomy_kill_switch_updated",
                scope_key,
                {"enabled": bool(enabled)},
            )
            conn.commit()
        return {"scope_key": scope_key, "enabled": bool(enabled), "updated_by": actor_id, "updated_at": now}

    def get_kill_switch_status(self, user_id: str) -> dict[str, Any]:
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT scope_key, enabled FROM autonomy_kill_switch WHERE scope_key IN ('global', ?)",
                (f"user:{user_id}",),
            ).fetchall()
        flags = {r["scope_key"]: bool(r["enabled"]) for r in rows}
        global_on = flags.get("global", False)
        user_on = flags.get(f"user:{user_id}", False)
        return {
            "global_enabled": global_on,
            "user_enabled": user_on,
            "halted": global_on or user_on,
        }

    def is_kill_switch_active(self, user_id: str) -> bool:
        return bool(self.get_kill_switch_status(user_id)["halted"])

    def create_policy(
        self,
        owner_id: str,
        action_type: str,
        max_risk_level: int = 1,
        max_daily_executions: int = 5,
        max_daily_spend: float = 0.0,
        resource_scope: str = "*",
        expires_in_hours: int = 168,
        explicit_confirmation: bool = False,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        if not owner_id:
            raise PermissionError("Authentication required")
        if not explicit_confirmation:
            raise PermissionError("Creating an autonomy policy requires explicit user confirmation.")
        if int(max_risk_level) < 0 or int(max_risk_level) > 1:
            raise ValueError("Autonomy policies are strictly capped at max_risk_level <= 1 (Level 2 and 3 always require explicit approval).")
        if int(max_daily_executions) < 1:
            raise ValueError("max_daily_executions must be >= 1.")
        if float(max_daily_spend) < 0.0:
            raise ValueError("max_daily_spend cannot be negative.")

        pid = f"pol-{uuid.uuid4().hex[:12]}"
        now_dt = _now_utc()
        now = now_dt.isoformat()
        expires_at = (now_dt + timedelta(hours=max(1, int(expires_in_hours)))).isoformat()

        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO autonomy_policies (
                    id, owner_id, tenant_id, action_type, resource_scope,
                    max_risk_level, max_daily_executions, max_daily_spend,
                    expires_at, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    pid,
                    owner_id,
                    tenant_id or f"tenant-{owner_id}",
                    action_type.strip(),
                    (resource_scope or "*").strip(),
                    int(max_risk_level),
                    int(max_daily_executions),
                    float(max_daily_spend),
                    expires_at,
                    now,
                    now,
                ),
            )
            self._audit(
                conn,
                owner_id,
                "autonomy_policy_created",
                pid,
                {
                    "action_type": action_type,
                    "max_risk_level": int(max_risk_level),
                    "max_daily_executions": int(max_daily_executions),
                    "expires_at": expires_at,
                },
            )
            conn.commit()
            row = conn.execute("SELECT * FROM autonomy_policies WHERE id = ?", (pid,)).fetchone()
        return dict(row)

    def list_policies(self, owner_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        if not owner_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            if tenant_id:
                rows = conn.execute(
                    "SELECT * FROM autonomy_policies WHERE owner_id = ? AND (tenant_id = '' OR tenant_id = ?) ORDER BY created_at DESC",
                    (owner_id, tenant_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM autonomy_policies WHERE owner_id = ? ORDER BY created_at DESC",
                    (owner_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    def revoke_policy(self, policy_id: str, owner_id: str, tenant_id: str = "") -> dict[str, Any]:
        if not owner_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            row = conn.execute("SELECT * FROM autonomy_policies WHERE id = ?", (policy_id,)).fetchone()
            if row is None:
                raise LookupError(f"Policy {policy_id} not found")
            if row["owner_id"] != owner_id:
                raise PermissionError("Not authorized to revoke this policy")
            if tenant_id and row["tenant_id"] and row["tenant_id"] != tenant_id:
                raise PermissionError("Not authorized to revoke this tenant policy")
            now = _now_iso()
            conn.execute(
                "UPDATE autonomy_policies SET status = 'revoked', updated_at = ? WHERE id = ? AND owner_id = ?",
                (now, policy_id, owner_id),
            )
            self._audit(conn, owner_id, "autonomy_policy_revoked", policy_id, {"revoked_at": now})
            conn.commit()
            updated = conn.execute("SELECT * FROM autonomy_policies WHERE id = ?", (policy_id,)).fetchone()
        return dict(updated)

    def find_active_policy(
        self,
        owner_id: str,
        tenant_id: str,
        action_type: str,
        risk_level: int,
    ) -> dict[str, Any] | None:
        if risk_level > 1 or self.is_kill_switch_active(owner_id):
            return None
        now = _now_iso()
        with self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM autonomy_policies
                WHERE owner_id = ?
                  AND (? = '' OR tenant_id = '' OR tenant_id = ?)
                  AND action_type IN (?, '*')
                  AND max_risk_level >= ?
                  AND status = 'active'
                  AND expires_at > ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (owner_id, tenant_id, tenant_id, action_type, int(risk_level), now),
            ).fetchall()
        return dict(rows[0]) if rows else None

    def reserve_quota_for_action(
        self,
        policy_id: str,
        owner_id: str,
        action_id: str,
        spend_amount: float = 0.0,
    ) -> dict[str, Any]:
        """
        Atomically reserve 1 daily execution (and optional spend) for `(policy_id, action_id)`.
        Idempotent per `action_id`: retries of the same `action_id` reuse the existing
        reservation without consuming additional quota.
        """
        if self.is_kill_switch_active(owner_id):
            raise PermissionError("Autonomy emergency kill switch is active.")

        now_dt = _now_utc()
        now = now_dt.isoformat()
        today = now_dt.strftime("%Y-%m-%d")

        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            existing_res = conn.execute(
                "SELECT * FROM autonomy_quota_reservations WHERE action_id = ?",
                (action_id,),
            ).fetchone()
            if existing_res is not None:
                conn.commit()
                return {"reserved": True, "reused": True, "policy_id": existing_res["policy_id"]}

            pol = conn.execute(
                "SELECT * FROM autonomy_policies WHERE id = ? AND owner_id = ?",
                (policy_id, owner_id),
            ).fetchone()
            if pol is None:
                conn.rollback()
                raise PermissionError("Autonomy policy not found or unauthorized.")
            if pol["status"] != "active" or pol["expires_at"] <= now:
                conn.rollback()
                raise PermissionError("Autonomy policy is revoked or expired.")
            if pol["max_risk_level"] > 1:
                conn.rollback()
                raise PermissionError("Policy exceeds maximum allowed autonomous risk level.")

            conn.execute(
                """
                INSERT OR IGNORE INTO autonomy_daily_usage (policy_id, date_utc, exec_count, spend_amount)
                VALUES (?, ?, 0, 0.0)
                """,
                (policy_id, today),
            )
            cur = conn.execute(
                """
                UPDATE autonomy_daily_usage
                SET exec_count = exec_count + 1,
                    spend_amount = spend_amount + ?
                WHERE policy_id = ?
                  AND date_utc = ?
                  AND exec_count < ?
                  AND (? = 0.0 OR spend_amount + ? <= ?)
                """,
                (
                    float(spend_amount),
                    policy_id,
                    today,
                    int(pol["max_daily_executions"]),
                    float(pol["max_daily_spend"]),
                    float(spend_amount),
                    float(pol["max_daily_spend"]),
                ),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise PermissionError("Autonomy daily quota or spend limit exceeded.")

            conn.execute(
                """
                INSERT INTO autonomy_quota_reservations (action_id, policy_id, date_utc, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (action_id, policy_id, today, now),
            )
            conn.commit()
        return {"reserved": True, "reused": False, "policy_id": policy_id}
