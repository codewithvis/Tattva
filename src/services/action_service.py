"""
Action Center, Proactive Recommendations, and Notification Service (Phase 8).
"""
from __future__ import annotations

from typing import Any

from src.action_engine import ActionEngine
from src.database import ConversationDatabase
from src.jobs import BackgroundJobManager
from src.proactive_monitor import ProactiveMonitor


class ActionService:
    """Framework-independent service wrapping `ActionEngine` and `ProactiveMonitor`."""

    def __init__(
        self,
        db: ConversationDatabase,
        job_manager: BackgroundJobManager | None = None,
    ) -> None:
        self.db = db
        self.engine = ActionEngine(db=db, job_manager=job_manager)
        self.monitor = ProactiveMonitor(db=db)

    def list_registry(self) -> list[dict[str, Any]]:
        return self.engine.list_registry()

    def list_recommendations(self, user_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.generate_recommendations(user_id=user_id, tenant_id=tenant_id)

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
        recommendation_id: str = "",
    ) -> dict[str, Any]:
        return self.engine.propose_action(
            owner_id=owner_id,
            action_type=action_type,
            title=title,
            parameters=parameters,
            tenant_id=tenant_id,
            description=description,
            reason=reason,
            evidence=evidence,
            scheduled_for=scheduled_for,
            recommendation_id=recommendation_id,
        )

    def list_actions(self, owner_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        return self.engine.list_actions(owner_id=owner_id, tenant_id=tenant_id)

    def get_action(self, action_id: str, owner_id: str, tenant_id: str = "") -> dict[str, Any]:
        return self.engine.get_action(action_id=action_id, owner_id=owner_id, tenant_id=tenant_id)

    def update_parameters(
        self,
        action_id: str,
        owner_id: str,
        parameters: dict[str, Any],
        tenant_id: str = "",
    ) -> dict[str, Any]:
        return self.engine.update_parameters(
            action_id=action_id,
            owner_id=owner_id,
            new_parameters=parameters,
            tenant_id=tenant_id,
        )

    def decide_approval(
        self,
        action_id: str,
        owner_id: str,
        decision: str,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        return self.engine.decide_approval(
            action_id=action_id,
            owner_id=owner_id,
            decision=decision,
            tenant_id=tenant_id,
        )

    def execute_action(
        self,
        action_id: str,
        owner_id: str,
        tenant_id: str = "",
        simulate_uncertain: bool = False,
        correlation_id: str = "",
    ) -> dict[str, Any]:
        return self.engine.execute_action(
            action_id=action_id,
            owner_id=owner_id,
            tenant_id=tenant_id,
            simulate_uncertain=simulate_uncertain,
            correlation_id=correlation_id,
        )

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
        return self.engine.reconcile_action(
            action_id=action_id,
            owner_id=owner_id,
            outcome=outcome,
            note=note,
            evidence_ref=evidence_ref,
            tenant_id=tenant_id,
            correlation_id=correlation_id,
        )

    def get_recommendation_metrics(self, user_id: str, tenant_id: str = "") -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.get_recommendation_metrics(user_id=user_id, tenant_id=tenant_id)

    def create_autonomy_policy(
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
        return self.engine.autonomy.create_policy(
            owner_id=owner_id,
            action_type=action_type,
            max_risk_level=max_risk_level,
            max_daily_executions=max_daily_executions,
            max_daily_spend=max_daily_spend,
            resource_scope=resource_scope,
            expires_in_hours=expires_in_hours,
            explicit_confirmation=explicit_confirmation,
            tenant_id=tenant_id,
        )

    def list_autonomy_policies(self, owner_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        return self.engine.autonomy.list_policies(owner_id=owner_id, tenant_id=tenant_id)

    def revoke_autonomy_policy(self, policy_id: str, owner_id: str, tenant_id: str = "") -> dict[str, Any]:
        return self.engine.autonomy.revoke_policy(policy_id=policy_id, owner_id=owner_id, tenant_id=tenant_id)

    def get_kill_switch(self, user_id: str) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.engine.autonomy.get_kill_switch_status(user_id=user_id)

    def set_kill_switch(self, scope_key: str, enabled: bool, actor_id: str) -> dict[str, Any]:
        return self.engine.autonomy.set_kill_switch(scope_key=scope_key, enabled=enabled, actor_id=actor_id)

    def run_due_scheduled_actions(
        self,
        owner_id: str,
        tenant_id: str = "",
        now_iso: str | None = None,
        correlation_id: str = "",
    ) -> list[dict[str, Any]]:
        return self.engine.run_due_scheduled_actions(
            owner_id=owner_id,
            tenant_id=tenant_id,
            now_iso=now_iso,
            correlation_id=correlation_id,
        )

    def record_recommendation_feedback(
        self,
        user_id: str,
        recommendation_key: str,
        decision: str,
        reason: str = "",
        evidence_hash: str = "",
        suppress_days: int = 7,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.record_feedback(
            user_id=user_id,
            recommendation_key=recommendation_key,
            decision=decision,
            reason=reason,
            evidence_hash=evidence_hash,
            suppress_days=suppress_days,
            tenant_id=tenant_id,
        )

    def list_audit_logs(
        self,
        user_id: str,
        limit: int = 50,
        correlation_id: str = "",
        tenant_id: str = "",
    ) -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            if correlation_id:
                rows = conn.execute(
                    """
                    SELECT * FROM audit_logs
                    WHERE user_id = ? AND correlation_id = ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (user_id, correlation_id, max(1, min(200, int(limit)))),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM audit_logs
                    WHERE user_id = ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (user_id, max(1, min(200, int(limit)))),
                ).fetchall()
        logs = [dict(r) for r in rows]
        if tenant_id:
            logs = [entry for entry in logs if not entry.get("tenant_id") or entry.get("tenant_id") == tenant_id]
        return logs

    def list_notifications(self, user_id: str, unread_only: bool = False) -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.list_notifications(user_id=user_id, unread_only=unread_only)

    def run_proactive_checks(self, user_id: str, tenant_id: str = "") -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        prefs = self.monitor.get_preferences(user_id=user_id, tenant_id=tenant_id)
        created = self.monitor.run_checks(
            user_id=user_id,
            consent_enabled=bool(prefs.get("proactive_enabled", True)),
        )
        return {"created": created, "proactive_enabled": prefs.get("proactive_enabled", True)}

    def mark_notification_read(self, user_id: str, notif_id: str) -> bool:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.mark_read(user_id=user_id, notif_id=notif_id)

    def dismiss_notification(self, user_id: str, notif_id: str) -> bool:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.dismiss_notification(user_id=user_id, notif_id=notif_id)

    def snooze_notification(self, user_id: str, notif_id: str, snooze_until: str) -> bool:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.snooze_notification(
            user_id=user_id, notif_id=notif_id, snooze_until=snooze_until
        )

    def get_preferences(self, user_id: str, tenant_id: str = "") -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.get_preferences(user_id=user_id, tenant_id=tenant_id)

    def update_preferences(
        self,
        user_id: str,
        proactive_enabled: bool = True,
        quiet_hours_start: str = "",
        quiet_hours_end: str = "",
        max_daily_notifications: int = 10,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.monitor.update_preferences(
            user_id=user_id,
            proactive_enabled=proactive_enabled,
            quiet_hours_start=quiet_hours_start,
            quiet_hours_end=quiet_hours_end,
            max_daily_notifications=max_daily_notifications,
            tenant_id=tenant_id,
        )
