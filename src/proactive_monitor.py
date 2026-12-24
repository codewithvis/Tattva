"""
Proactive Assistant & Notification Engine for TATTVA (Phase K + Phase 8 + Phase 9).

Monitors user-approved situations, pending workflow deadlines, and
document expiry dates to generate actionable reminders while enforcing:
- Quiet hours
- Atomic daily notification limits (`notification_daily_counts`)
- Snoozed notification resurfacing
- Bounded recommendation feedback suppression with renewed-evidence bypass
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from src.database import ConversationDatabase


def _compute_evidence_hash(evidence: list[str], extra: str = "") -> str:
    payload = json.dumps({"evidence": sorted(evidence or []), "extra": extra}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class ProactiveMonitor:
    """Generates and manages opt-in proactive notifications and recommendations."""

    def __init__(self, db: ConversationDatabase) -> None:
        self.db = db

    @staticmethod
    def _now_utc() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def is_within_quiet_hours(
        quiet_start: str,
        quiet_end: str,
        current_hhmm: str | None = None,
    ) -> bool:
        """Return True if `current_hhmm` (`HH:MM`) falls inside `[quiet_start, quiet_end)`."""
        qs = (quiet_start or "").strip()
        qe = (quiet_end or "").strip()
        if not qs or not qe or qs == qe:
            return False
        now_hhmm = current_hhmm or datetime.now(timezone.utc).strftime("%H:%M")
        if qs < qe:
            return qs <= now_hhmm < qe
        # Overnight window (e.g. 22:00 to 07:00)
        return now_hhmm >= qs or now_hhmm < qe

    def _claim_daily_quota(self, user_id: str, max_daily: int) -> bool:
        """Atomically reserve one daily notification slot using SQLite `BEGIN IMMEDIATE`."""
        today = self._now_utc().strftime("%Y-%m-%d")
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT OR IGNORE INTO notification_daily_counts (user_id, date_utc, sent_count)
                VALUES (?, ?, 0);
                """,
                (user_id, today),
            )
            cur = conn.execute(
                """
                UPDATE notification_daily_counts
                SET sent_count = sent_count + 1
                WHERE user_id = ? AND date_utc = ? AND sent_count < ?;
                """,
                (user_id, today, max(1, int(max_daily))),
            )
            conn.commit()
        return int(cur.rowcount or 0) == 1

    def create_notification(
        self,
        user_id: str,
        notif_type: str,
        title: str,
        message: str,
        due_date: str = "",
        tenant_id: str = "",
        dedup_key: str = "",
        enforce_policy: bool = False,
        current_hhmm: str | None = None,
    ) -> str | None:
        if enforce_policy:
            prefs = self.get_preferences(user_id=user_id, tenant_id=tenant_id)
            if not prefs.get("proactive_enabled", True):
                return None
            if self.is_within_quiet_hours(
                prefs.get("quiet_hours_start", ""),
                prefs.get("quiet_hours_end", ""),
                current_hhmm=current_hhmm,
            ):
                return None
            if not self._claim_daily_quota(
                user_id=user_id,
                max_daily=int(prefs.get("max_daily_notifications", 10)),
            ):
                return None

        nid = str(uuid.uuid4())
        with self.db._connect() as conn:
            if dedup_key:
                existing = conn.execute(
                    "SELECT id FROM notifications WHERE user_id = ? AND dedup_key = ? AND status != 'dismissed' LIMIT 1;",
                    (user_id, dedup_key),
                ).fetchone()
                if existing is not None:
                    return None
            conn.execute(
                """
                INSERT INTO notifications (id, user_id, tenant_id, notif_type, title, message, due_date, is_read, status, dedup_key, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'unread', ?, ?);
                """,
                (nid, user_id, tenant_id or f"tenant-{user_id}", notif_type, title, message, due_date, dedup_key, self._now_iso()),
            )
            conn.commit()
        return nid

    def resurface_snoozed_notifications(self, user_id: str, now_iso: str | None = None) -> int:
        """Resurface any snoozed notifications whose `snoozed_until` has elapsed."""
        now_val = now_iso or self._now_iso()
        with self.db._connect() as conn:
            cur = conn.execute(
                """
                UPDATE notifications
                SET status = 'unread', is_read = 0, snoozed_until = ''
                WHERE user_id = ? AND status = 'snoozed' AND snoozed_until != '' AND snoozed_until <= ?;
                """,
                (user_id, now_val),
            )
            conn.commit()
        return int(cur.rowcount or 0)

    def run_checks(
        self,
        user_id: str,
        consent_enabled: bool = True,
        current_hhmm: str | None = None,
    ) -> int:
        """
        Scan active high-urgency situations & personal document expiries to create
        new notifications while respecting consent, quiet hours, and atomic daily caps.
        """
        if not consent_enabled:
            return 0

        self.resurface_snoozed_notifications(user_id)
        prefs = self.get_preferences(user_id=user_id)
        if not prefs.get("proactive_enabled", True):
            return 0
        if self.is_within_quiet_hours(
            prefs.get("quiet_hours_start", ""),
            prefs.get("quiet_hours_end", ""),
            current_hhmm=current_hhmm,
        ):
            return 0

        created = 0
        existing_titles = {n["title"] for n in self.list_notifications(user_id)}

        with self.db._connect() as conn:
            urgent_sits = conn.execute(
                "SELECT id, title, deadline FROM situations WHERE user_id = ? AND status = 'active' AND urgency IN ('high', 'medium');",
                (user_id,),
            ).fetchall()
            for sit in urgent_sits:
                t = f"Upcoming Deadline: {sit['title']}"
                if t not in existing_titles:
                    nid = self.create_notification(
                        user_id=user_id,
                        notif_type="situation_deadline",
                        title=t,
                        message=f"Active situation '{sit['title']}' has deadline: {sit['deadline'] or 'Soon'}.",
                        due_date=sit["deadline"] or "",
                        dedup_key=f"sit:{sit['id']}",
                        enforce_policy=True,
                        current_hhmm=current_hhmm,
                    )
                    if nid:
                        created += 1

            expiring_docs = conn.execute(
                "SELECT id, document_name, expiry_date FROM documents WHERE owner_id = ? AND scope = 'private' AND expiry_date != '';",
                (user_id,),
            ).fetchall()
            for doc in expiring_docs:
                t = f"Document Expiry Alert: {doc['document_name']}"
                if t not in existing_titles:
                    nid = self.create_notification(
                        user_id=user_id,
                        notif_type="document_expiry",
                        title=t,
                        message=f"Your document '{doc['document_name']}' has an expiry date on {doc['expiry_date']}.",
                        due_date=doc["expiry_date"],
                        dedup_key=f"doc:{doc['id']}",
                        enforce_policy=True,
                        current_hhmm=current_hhmm,
                    )
                    if nid:
                        created += 1

            soon_cutoff = (self._now_utc() + timedelta(days=14)).isoformat()
            expiring_conns = conn.execute(
                """
                SELECT id, display_name, credential_expires_at
                FROM connector_accounts
                WHERE owner_id = ? AND status = 'connected'
                  AND credential_expires_at != '' AND credential_expires_at <= ?;
                """,
                (user_id, soon_cutoff),
            ).fetchall()
            for ca in expiring_conns:
                t = f"Connector Credential Expiring: {ca['display_name']}"
                if t not in existing_titles:
                    nid = self.create_notification(
                        user_id=user_id,
                        notif_type="credential_expiry",
                        title=t,
                        message=f"Connector '{ca['display_name']}' credential expires at {ca['credential_expires_at']}. Consider rotating or updating it.",
                        due_date=ca["credential_expires_at"],
                        dedup_key=f"conn-exp:{ca['id']}",
                        enforce_policy=True,
                        current_hhmm=current_hhmm,
                    )
                    if nid:
                        created += 1

        return created

    def get_recommendation_metrics(self, user_id: str, tenant_id: str = "") -> dict[str, Any]:
        """
        Compute observational outcome metrics linking recommendations to action_requests
        and recommendation_feedback. Never claims causal uplift.
        """
        with self.db._connect() as conn:
            act_rows = conn.execute(
                """
                SELECT approval_status, execution_status
                FROM action_requests
                WHERE owner_id = ? AND (? = '' OR tenant_id = '' OR tenant_id = ?)
                  AND recommendation_id != '';
                """,
                (user_id, tenant_id, tenant_id),
            ).fetchall()
            fb_rows = conn.execute(
                """
                SELECT decision FROM recommendation_feedback
                WHERE user_id = ? AND (? = '' OR tenant_id = '' OR tenant_id = ?);
                """,
                (user_id, tenant_id, tenant_id),
            ).fetchall()

        proposed = len(act_rows)
        approved = sum(1 for r in act_rows if r["approval_status"] in ("approved", "not_required"))
        executed = sum(
            1
            for r in act_rows
            if r["execution_status"] in ("completed", "submitted", "verified_delivered", "failed", "uncertain", "conflicted")
        )
        submitted = sum(1 for r in act_rows if r["execution_status"] == "submitted")
        verified = sum(1 for r in act_rows if r["execution_status"] == "verified_delivered")
        failed = sum(1 for r in act_rows if r["execution_status"] == "failed")

        accepted = sum(1 for r in fb_rows if r["decision"] == "accepted") + proposed
        dismissed = sum(1 for r in fb_rows if r["decision"] in ("dismissed", "rejected"))

        return {
            "methodology": "observational_association",
            "disclaimer": "Counts reflect observed associations between recommendations and user actions, not causal uplift.",
            "proposed": proposed,
            "accepted": accepted,
            "approved": approved,
            "executed": executed,
            "submitted": submitted,
            "verified": verified,
            "failed": failed,
            "dismissed": dismissed,
        }

    def list_notifications(self, user_id: str, unread_only: bool = False) -> list[dict]:
        self.resurface_snoozed_notifications(user_id)
        query = "SELECT * FROM notifications WHERE user_id = ? AND status NOT IN ('dismissed', 'snoozed')"
        if unread_only:
            query += " AND is_read = 0"
        query += " ORDER BY created_at DESC;"
        with self.db._connect() as conn:
            rows = conn.execute(query, (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def mark_read(self, user_id: str, notif_id: str) -> bool:
        with self.db._connect() as conn:
            cur = conn.execute(
                "UPDATE notifications SET is_read = 1, status = 'read' WHERE id = ? AND user_id = ?;",
                (notif_id, user_id),
            )
            conn.commit()
        return int(cur.rowcount or 0) > 0

    def dismiss_notification(self, user_id: str, notif_id: str) -> bool:
        with self.db._connect() as conn:
            cur = conn.execute(
                "UPDATE notifications SET status = 'dismissed', is_read = 1 WHERE id = ? AND user_id = ?;",
                (notif_id, user_id),
            )
            conn.commit()
        return int(cur.rowcount or 0) > 0

    def snooze_notification(self, user_id: str, notif_id: str, snooze_until: str) -> bool:
        with self.db._connect() as conn:
            cur = conn.execute(
                "UPDATE notifications SET status = 'snoozed', snoozed_until = ? WHERE id = ? AND user_id = ?;",
                (snooze_until, notif_id, user_id),
            )
            conn.commit()
        return int(cur.rowcount or 0) > 0

    def get_preferences(self, user_id: str, tenant_id: str = "") -> dict:
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM notification_preferences WHERE user_id = ?;",
                (user_id,),
            ).fetchone()
        if row is not None:
            d = dict(row)
            d["proactive_enabled"] = bool(d.get("proactive_enabled", 1))
            return d
        return {
            "user_id": user_id,
            "tenant_id": tenant_id or f"tenant-{user_id}",
            "proactive_enabled": True,
            "quiet_hours_start": "",
            "quiet_hours_end": "",
            "max_daily_notifications": 10,
            "updated_at": self._now_iso(),
        }

    def update_preferences(
        self,
        user_id: str,
        proactive_enabled: bool = True,
        quiet_hours_start: str = "",
        quiet_hours_end: str = "",
        max_daily_notifications: int = 10,
        tenant_id: str = "",
    ) -> dict:
        now = self._now_iso()
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO notification_preferences (
                    user_id, tenant_id, proactive_enabled, quiet_hours_start,
                    quiet_hours_end, max_daily_notifications, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    proactive_enabled = excluded.proactive_enabled,
                    quiet_hours_start = excluded.quiet_hours_start,
                    quiet_hours_end = excluded.quiet_hours_end,
                    max_daily_notifications = excluded.max_daily_notifications,
                    updated_at = excluded.updated_at;
                """,
                (
                    user_id,
                    tenant_id or f"tenant-{user_id}",
                    1 if proactive_enabled else 0,
                    quiet_hours_start.strip(),
                    quiet_hours_end.strip(),
                    max(1, min(100, int(max_daily_notifications))),
                    now,
                ),
            )
            conn.commit()
        return self.get_preferences(user_id=user_id, tenant_id=tenant_id)

    def record_feedback(
        self,
        user_id: str,
        recommendation_key: str,
        decision: str,
        reason: str = "",
        evidence_hash: str = "",
        suppress_days: int = 7,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        """Record bounded user feedback on a recommendation (max suppression 30 days)."""
        if decision not in ("accepted", "dismissed", "rejected", "helpful"):
            raise ValueError("Invalid feedback decision.")
        bounded_days = max(1, min(30, int(suppress_days)))
        now_dt = self._now_utc()
        now = now_dt.isoformat()
        suppress_until = (
            (now_dt + timedelta(days=bounded_days)).isoformat()
            if decision in ("dismissed", "rejected")
            else ""
        )
        fid = f"fb-{uuid.uuid4().hex[:12]}"
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO recommendation_feedback (
                    id, user_id, tenant_id, recommendation_key, decision,
                    reason, evidence_hash, suppress_until, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, recommendation_key) DO UPDATE SET
                    decision = excluded.decision,
                    reason = excluded.reason,
                    evidence_hash = excluded.evidence_hash,
                    suppress_until = excluded.suppress_until,
                    updated_at = excluded.updated_at;
                """,
                (
                    fid,
                    user_id,
                    tenant_id or f"tenant-{user_id}",
                    recommendation_key,
                    decision,
                    reason.strip(),
                    evidence_hash,
                    suppress_until,
                    now,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM recommendation_feedback WHERE user_id = ? AND recommendation_key = ?;",
                (user_id, recommendation_key),
            ).fetchone()
        return dict(row) if row else {}

    def _is_suppressed(
        self,
        conn: Any,
        user_id: str,
        rec_key: str,
        current_evidence_hash: str,
    ) -> bool:
        row = conn.execute(
            "SELECT decision, evidence_hash, suppress_until FROM recommendation_feedback WHERE user_id = ? AND recommendation_key = ?;",
            (user_id, rec_key),
        ).fetchone()
        if row is None:
            return False
        if row["decision"] not in ("dismissed", "rejected"):
            return False
        # Renewed evidence (hash changed) automatically unsuppresses
        if row["evidence_hash"] and current_evidence_hash and row["evidence_hash"] != current_evidence_hash:
            return False
        sup = row["suppress_until"] or ""
        if not sup:
            return False
        return sup > self._now_iso()

    def generate_recommendations(self, user_id: str, tenant_id: str = "") -> list[dict]:
        """
        Deterministically identify evidence-backed proactive recommendations,
        filtering out actively suppressed items unless evidence has renewed.
        """
        prefs = self.get_preferences(user_id=user_id, tenant_id=tenant_id)
        if not prefs.get("proactive_enabled", True):
            return []

        recs: list[dict] = []
        with self.db._connect() as conn:
            sits = conn.execute(
                "SELECT id, title, deadline, urgency, updated_at FROM situations WHERE user_id = ? AND status = 'active' ORDER BY updated_at DESC LIMIT 5;",
                (user_id,),
            ).fetchall()
            for s in sits:
                rec_key = f"rec-sit-{s['id']}"
                ev = [f"situation:{s['id']}"]
                ev_hash = _compute_evidence_hash(ev, f"{s['deadline']}|{s['urgency']}|{s['updated_at']}")
                if self._is_suppressed(conn, user_id, rec_key, ev_hash):
                    continue
                recs.append(
                    {
                        "recommendation_id": rec_key,
                        "action_type": "create_personal_task",
                        "title": f"Track next steps for: {s['title']}",
                        "reason": f"Active situation ({s['urgency']} urgency) with deadline: {s['deadline'] or 'unspecified'}.",
                        "evidence": ev,
                        "evidence_hash": ev_hash,
                        "suggested_parameters": {
                            "title": f"Follow up: {s['title']}",
                            "due_date": s["deadline"] or "",
                        },
                        "confidence": 0.85,
                    }
                )

            docs = conn.execute(
                "SELECT id, document_name, expiry_date FROM documents WHERE owner_id = ? AND scope = 'private' AND expiry_date != '' ORDER BY expiry_date ASC LIMIT 5;",
                (user_id,),
            ).fetchall()
            for d in docs:
                rec_key = f"rec-doc-{d['id']}"
                ev = [f"document:{d['id']}"]
                ev_hash = _compute_evidence_hash(ev, str(d["expiry_date"]))
                if self._is_suppressed(conn, user_id, rec_key, ev_hash):
                    continue
                recs.append(
                    {
                        "recommendation_id": rec_key,
                        "action_type": "schedule_reminder",
                        "title": f"Renewal reminder for {d['document_name']}",
                        "reason": f"Document expiry date recorded as {d['expiry_date']}.",
                        "evidence": ev,
                        "evidence_hash": ev_hash,
                        "suggested_parameters": {
                            "title": f"Renew {d['document_name']}",
                            "message": f"Document '{d['document_name']}' expires on {d['expiry_date']}.",
                            "due_date": d["expiry_date"],
                        },
                        "confidence": 0.9,
                    }
                )

            wfs = conn.execute(
                "SELECT id, title, updated_at FROM workflows WHERE user_id = ? AND status = 'pending_approval' ORDER BY updated_at DESC LIMIT 5;",
                (user_id,),
            ).fetchall()
            for w in wfs:
                rec_key = f"rec-wf-{w['id']}"
                ev = [f"workflow:{w['id']}"]
                ev_hash = _compute_evidence_hash(ev, str(w["updated_at"]))
                if self._is_suppressed(conn, user_id, rec_key, ev_hash):
                    continue
                recs.append(
                    {
                        "recommendation_id": rec_key,
                        "action_type": "transition_workflow_state",
                        "title": f"Review pending workflow: {w['title']}",
                        "reason": "Workflow is awaiting your explicit approval or rejection.",
                        "evidence": ev,
                        "evidence_hash": ev_hash,
                        "suggested_parameters": {"workflow_id": w["id"], "decision": "approve"},
                        "confidence": 0.95,
                    }
                )
        return recs
