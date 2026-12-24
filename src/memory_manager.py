"""
Governed Contextual Memory & Personal Context Graph for TATTVA (Phase I + Phase 7).

Provides:
- 12 structured memory categories with explicit, candidate, temporary, and derived types
- User-governed lifecycle (confirm, correct with historical supersession, reject, delete, privacy delete)
- Temporal validity (`observed_at`, `valid_from`, `valid_until`, `last_confirmed_at`)
- Contradiction detection (never silently merging conflicting facts)
- Sensitivity & access-scope enforcement (`personal`, `tenant_shared`, `permission_shared`)
- Lightweight relational Personal Context Graph (`personal_context_edges`)
- Prompt-injection sanitization and explainable context selection ("Why did TATTVA use this?")
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from src.database import ConversationDatabase

MEMORY_CATEGORIES = (
    "identity",
    "preferences",
    "goals",
    "responsibilities",
    "relationships",
    "projects",
    "events",
    "commitments",
    "patterns",
    "instructions",
    "historical",
    "temporary",
    "context",  # backward-compatible Phase I default
    "location",  # backward-compatible Phase I category
)

MEMORY_TYPES = ("explicit", "candidate", "temporary", "derived")
GOVERNANCE_STATUSES = ("confirmed", "candidate", "rejected", "superseded", "expired")
SENSITIVITY_LEVELS = ("standard", "sensitive", "restricted")
ACCESS_SCOPES = ("personal", "tenant_shared", "permission_shared")

_INJECTION_PATTERNS = (
    r"ignore (?:all )?previous instructions",
    r"disregard (?:the )?system prompt",
    r"you are now ",
    r"reveal (?:your )?api key",
)


def _sanitize_memory_text(text: str) -> str:
    cleaned = (text or "").strip()
    for pat in _INJECTION_PATTERNS:
        cleaned = re.sub(pat, "[FILTERED_UNTRUSTED_TEXT]", cleaned, flags=re.IGNORECASE)
    return cleaned


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9\u0900-\u097f]+", (text or "").lower()))


def _parse_iso_date(val: str) -> str:
    """Normalize ISO date/timestamp prefix `YYYY-MM-DD` for safe lexical comparison."""
    s = (val or "").strip()
    return s[:10] if len(s) >= 10 else ""


class MemoryManager:
    """Manages governed personal memory, permissions, provenance, and context graph."""

    def __init__(self, db: ConversationDatabase) -> None:
        self.db = db

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def save_memory(
        self,
        user_id: str,
        content: str,
        category: str = "context",
        importance: float = 0.5,
        consent_granted: bool = True,
        retention_days: int = 365,
        *,
        tenant_id: str = "",
        memory_type: str = "explicit",
        governance_status: str | None = None,
        confidence: float = 1.0,
        attributes: dict[str, Any] | None = None,
        source_type: str = "user",
        source_ref: str = "",
        observed_at: str = "",
        valid_from: str = "",
        valid_until: str = "",
        sensitivity: str = "standard",
        access_scope: str = "personal",
    ) -> str:
        if not user_id:
            raise PermissionError("user_id is required to store memory.")
        if not consent_granted and memory_type != "candidate":
            raise PermissionError("Cannot store personal memory without explicit user consent.")
        if category not in MEMORY_CATEGORIES:
            raise ValueError(f"Unsupported memory category '{category}'.")
        if memory_type not in MEMORY_TYPES:
            raise ValueError(f"Unsupported memory_type '{memory_type}'.")
        if sensitivity not in SENSITIVITY_LEVELS:
            raise ValueError(f"Unsupported sensitivity '{sensitivity}'.")
        if access_scope not in ACCESS_SCOPES:
            raise ValueError(f"Unsupported access_scope '{access_scope}'.")

        clean_content = (content or "").strip()
        if not clean_content:
            raise ValueError("Memory content cannot be empty.")

        status = governance_status or ("candidate" if memory_type == "candidate" else "confirmed")
        if status not in GOVERNANCE_STATUSES:
            raise ValueError(f"Unsupported governance_status '{status}'.")

        mem_id = str(uuid.uuid4())
        now = self._now_iso()
        obs = observed_at or now
        v_from = valid_from or (obs[:10] if status == "confirmed" else "")
        last_conf = now if status == "confirmed" else ""
        consent_flag = 1 if (consent_granted or status == "confirmed") else 0

        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO memories (
                    id, user_id, tenant_id, category, content, importance,
                    consent_granted, retention_days, memory_type, governance_status,
                    confidence, attributes_json, source_type, source_ref,
                    observed_at, valid_from, valid_until, last_confirmed_at,
                    sensitivity, access_scope, superseded_by, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?);
                """,
                (
                    mem_id,
                    user_id,
                    tenant_id or f"tenant-{user_id}",
                    category,
                    clean_content,
                    float(importance),
                    consent_flag,
                    int(retention_days),
                    memory_type,
                    status,
                    max(0.0, min(1.0, float(confidence))),
                    json.dumps(attributes or {}, ensure_ascii=False),
                    source_type,
                    source_ref,
                    obs,
                    v_from,
                    valid_until,
                    last_conf,
                    sensitivity,
                    access_scope,
                    now,
                    now,
                ),
            )
            if source_ref and source_type in ("document", "conversation"):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO lineage_edges
                    (user_id, source_type, source_id, derived_type, derived_id, created_at)
                    VALUES (?, ?, ?, 'memory', ?, ?)
                    """,
                    (user_id, source_type, source_ref, mem_id, now),
                )
            conn.commit()
        return mem_id

    def propose_candidate_memory(
        self,
        user_id: str,
        content: str,
        category: str = "context",
        source_type: str = "inferred",
        source_ref: str = "",
        confidence: float = 0.65,
        attributes: dict[str, Any] | None = None,
        tenant_id: str = "",
    ) -> str:
        """Create a candidate memory requiring explicit user confirmation before use."""
        return self.save_memory(
            user_id=user_id,
            content=content,
            category=category,
            importance=0.4,
            consent_granted=False,
            tenant_id=tenant_id,
            memory_type="candidate",
            governance_status="candidate",
            confidence=confidence,
            attributes=attributes,
            source_type=source_type,
            source_ref=source_ref,
        )

    def confirm_memory(self, user_id: str, memory_id: str) -> dict[str, Any]:
        """Confirm a candidate or stale memory as active and user-verified."""
        mem = self.get_memory(user_id=user_id, memory_id=memory_id, require_owner=True)
        now = self._now_iso()
        new_type = "explicit" if mem.get("memory_type") == "candidate" else mem.get("memory_type", "explicit")
        with self.db._connect() as conn:
            conn.execute(
                """
                UPDATE memories
                SET governance_status = 'confirmed',
                    consent_granted = 1,
                    memory_type = ?,
                    confidence = CASE WHEN memory_type = 'candidate' THEN 1.0 ELSE confidence END,
                    last_confirmed_at = ?,
                    valid_from = CASE WHEN valid_from = '' THEN ? ELSE valid_from END,
                    updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (new_type, now, now[:10], now, memory_id, user_id),
            )
            conn.commit()
        return self.get_memory(user_id=user_id, memory_id=memory_id, require_owner=True)

    def reject_memory(self, user_id: str, memory_id: str) -> dict[str, Any]:
        """Reject a candidate memory so it is never used in reasoning."""
        self.get_memory(user_id=user_id, memory_id=memory_id, require_owner=True)
        now = self._now_iso()
        with self.db._connect() as conn:
            conn.execute(
                """
                UPDATE memories
                SET governance_status = 'rejected',
                    consent_granted = 0,
                    updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (now, memory_id, user_id),
            )
            conn.commit()
        return self.get_memory(user_id=user_id, memory_id=memory_id, require_owner=True)

    def correct_memory(
        self,
        user_id: str,
        memory_id: str,
        new_content: str,
        preserve_history: bool = True,
        valid_from: str = "",
    ) -> dict[str, Any]:
        """
        Correct a memory. When `preserve_history=True` (default), marks the old record
        as `superseded` (setting `valid_until`) and creates a new `confirmed` record
        linked via `superseded_by` so historical facts are never silently overwritten.
        """
        old = self.get_memory(user_id=user_id, memory_id=memory_id, require_owner=True)
        clean = (new_content or "").strip()
        if not clean:
            raise ValueError("Corrected memory content cannot be empty.")

        now = self._now_iso()
        if not preserve_history:
            with self.db._connect() as conn:
                conn.execute(
                    """
                    UPDATE memories
                    SET content = ?, last_confirmed_at = ?, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (clean, now, now, memory_id, user_id),
                )
                conn.commit()
            return self.get_memory(user_id=user_id, memory_id=memory_id, require_owner=True)

        new_id = self.save_memory(
            user_id=user_id,
            content=clean,
            category=old.get("category", "context"),
            importance=float(old.get("importance", 0.6)),
            consent_granted=True,
            retention_days=int(old.get("retention_days", 365)),
            tenant_id=old.get("tenant_id", ""),
            memory_type="explicit",
            governance_status="confirmed",
            confidence=1.0,
            attributes=old.get("attributes") or {},
            source_type="user",
            source_ref=f"supersedes:{memory_id}",
            valid_from=valid_from or now[:10],
            sensitivity=old.get("sensitivity", "standard"),
            access_scope=old.get("access_scope", "personal"),
        )
        end_date = valid_from or now[:10]
        with self.db._connect() as conn:
            conn.execute(
                """
                UPDATE memories
                SET governance_status = 'superseded',
                    valid_until = CASE WHEN valid_until = '' THEN ? ELSE valid_until END,
                    superseded_by = ?,
                    updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (end_date, new_id, now, memory_id, user_id),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO lineage_edges
                (user_id, source_type, source_id, derived_type, derived_id, created_at)
                VALUES (?, 'memory', ?, 'memory', ?, ?)
                """,
                (user_id, memory_id, new_id, now),
            )
            conn.commit()
        return self.get_memory(user_id=user_id, memory_id=new_id, require_owner=True)

    def get_memory(
        self,
        user_id: str,
        memory_id: str,
        tenant_id: str = "",
        require_owner: bool = False,
    ) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?;", (memory_id,)).fetchone()
        if row is None:
            raise LookupError(f"Memory {memory_id} not found")
        rec = self._row_to_dict(row)
        if require_owner:
            if rec["user_id"] != user_id:
                raise PermissionError("Only the memory owner can modify or delete this memory.")
        elif not self.can_access_memory(user_id=user_id, memory_record=rec, tenant_id=tenant_id):
            raise PermissionError("Not authorized to access this memory.")
        return rec

    def can_access_memory(
        self,
        user_id: str,
        memory_record: dict[str, Any],
        tenant_id: str = "",
    ) -> bool:
        if memory_record["user_id"] == user_id:
            return True
        scope = memory_record.get("access_scope", "personal")
        if scope == "personal":
            return False
        if scope == "tenant_shared":
            # Tenant-shared requires matching tenant AND explicit tenant policy (non-restricted)
            return (
                bool(tenant_id)
                and memory_record.get("tenant_id") == tenant_id
                and memory_record.get("sensitivity", "standard") != "restricted"
            )
        if scope == "permission_shared":
            with self.db._connect() as conn:
                row = conn.execute(
                    """
                    SELECT 1 FROM resource_permissions
                    WHERE resource_type = 'memory' AND resource_id = ? AND principal_id = ?
                    """,
                    (memory_record["id"], user_id),
                ).fetchone()
            return row is not None
        return False

    def grant_resource_permission(
        self,
        owner_id: str,
        resource_type: str,
        resource_id: str,
        principal_id: str,
        permission: str = "read",
        tenant_id: str = "",
    ) -> str:
        if resource_type == "memory":
            mem = self.get_memory(user_id=owner_id, memory_id=resource_id, require_owner=True)
            with self.db._connect() as conn:
                conn.execute(
                    "UPDATE memories SET access_scope = 'permission_shared', updated_at = ? WHERE id = ? AND user_id = ?",
                    (self._now_iso(), resource_id, owner_id),
                )
                conn.commit()
            tenant_id = tenant_id or mem.get("tenant_id", "")

        perm_id = f"perm-{uuid.uuid4().hex[:12]}"
        now = self._now_iso()
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO resource_permissions (id, resource_type, resource_id, owner_id, tenant_id, principal_id, permission, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(resource_type, resource_id, principal_id)
                DO UPDATE SET permission = excluded.permission
                """,
                (perm_id, resource_type, resource_id, owner_id, tenant_id, principal_id, permission, now),
            )
            conn.commit()
        return perm_id

    def revoke_resource_permission(
        self,
        owner_id: str,
        resource_type: str,
        resource_id: str,
        principal_id: str,
    ) -> bool:
        with self.db._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM resource_permissions
                WHERE owner_id = ? AND resource_type = ? AND resource_id = ? AND principal_id = ?
                """,
                (owner_id, resource_type, resource_id, principal_id),
            )
            conn.commit()
        return int(cur.rowcount or 0) > 0

    def list_memories(
        self,
        user_id: str,
        include_candidates: bool = False,
        include_historical: bool = True,
        tenant_id: str = "",
    ) -> list[dict]:
        with self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM memories
                WHERE user_id = ?
                ORDER BY updated_at DESC;
                """,
                (user_id,),
            ).fetchall()

            shared_rows = []
            if tenant_id:
                shared_rows = conn.execute(
                    """
                    SELECT DISTINCT m.* FROM memories m
                    LEFT JOIN resource_permissions rp
                      ON rp.resource_type = 'memory' AND rp.resource_id = m.id AND rp.principal_id = ?
                    WHERE m.user_id != ?
                      AND (
                        (m.access_scope = 'tenant_shared' AND m.tenant_id = ? AND m.sensitivity != 'restricted')
                        OR (m.access_scope = 'permission_shared' AND rp.principal_id = ?)
                      )
                    ORDER BY m.updated_at DESC;
                    """,
                    (user_id, user_id, tenant_id, user_id),
                ).fetchall()

        results: list[dict] = []
        for row in list(rows) + list(shared_rows):
            rec = self._row_to_dict(row)
            status = rec.get("governance_status", "confirmed")
            if status == "rejected":
                continue
            if status == "candidate" and not include_candidates:
                continue
            if status in ("superseded", "expired") and not include_historical:
                continue
            if rec.get("consent_granted", 0) == 0 and status != "candidate":
                continue
            results.append(rec)
        return results

    def search_memories(
        self,
        user_id: str,
        query: str = "",
        category: str | None = None,
        status: str | None = None,
        tenant_id: str = "",
        include_candidates: bool = True,
    ) -> list[dict[str, Any]]:
        memories = self.list_memories(
            user_id=user_id,
            include_candidates=include_candidates,
            include_historical=True,
            tenant_id=tenant_id,
        )
        q_lower = (query or "").strip().lower()
        filtered: list[dict[str, Any]] = []
        for m in memories:
            if category and m.get("category") != category:
                continue
            if status and m.get("governance_status") != status:
                continue
            if q_lower and q_lower not in m.get("content", "").lower() and q_lower not in m.get("category", "").lower():
                continue
            filtered.append(m)
        return filtered

    def get_memory_provenance(self, user_id: str, memory_id: str) -> dict[str, Any]:
        mem = self.get_memory(user_id=user_id, memory_id=memory_id, require_owner=False)
        with self.db._connect() as conn:
            edges = conn.execute(
                """
                SELECT * FROM lineage_edges
                WHERE user_id = ? AND (derived_id = ? OR source_id = ?)
                ORDER BY created_at DESC
                """,
                (mem["user_id"], memory_id, memory_id),
            ).fetchall()
            ctx_edges = conn.execute(
                """
                SELECT * FROM personal_context_edges
                WHERE owner_id = ? AND provenance_id = ?
                ORDER BY created_at DESC
                """,
                (mem["user_id"], memory_id),
            ).fetchall()
        return {
            "memory": mem,
            "lineage_edges": [dict(r) for r in edges],
            "context_edges": [dict(r) for r in ctx_edges],
        }

    def select_relevant_context(
        self,
        user_id: str,
        query: str,
        as_of_date: str | None = None,
        tenant_id: str = "",
        include_sensitive: bool = True,
        limit: int = 5,
    ) -> dict[str, Any]:
        """
        Permissioned, temporal-aware, contradiction-aware memory selection.
        Never blindly injects unrelated memories when lexical/attribute overlap is zero.
        Returns `{context_lines, used_memories, warnings}`.
        """
        q_tokens = _tokenize(query)
        if not q_tokens:
            return {"context_lines": [], "used_memories": [], "warnings": []}

        today = _parse_iso_date(as_of_date or self._now_iso())
        historical_mode = bool(as_of_date)
        memories = self.list_memories(
            user_id=user_id,
            include_candidates=False,
            include_historical=historical_mode,
            tenant_id=tenant_id,
        )

        scored: list[tuple[float, dict[str, Any], str]] = []
        warnings: list[str] = []
        active_by_topic: dict[str, list[dict[str, Any]]] = {}

        for mem in memories:
            status = mem.get("governance_status", "confirmed")
            if status in ("candidate", "rejected"):
                continue
            if not historical_mode and status in ("superseded", "expired"):
                continue
            if not include_sensitive and mem.get("sensitivity") in ("sensitive", "restricted"):
                continue

            v_from = _parse_iso_date(mem.get("valid_from", ""))
            v_until = _parse_iso_date(mem.get("valid_until", ""))
            if v_from and today and v_from > today:
                continue
            if v_until and today and v_until < today:
                continue

            m_tokens = _tokenize(f"{mem.get('category', '')} {mem.get('content', '')}")
            overlap_tokens = q_tokens & m_tokens
            if not overlap_tokens:
                continue
            overlap = len(overlap_tokens) / max(len(q_tokens), 1)
            conf = float(mem.get("confidence", 1.0))
            imp = float(mem.get("importance", 0.5))
            score = 0.65 * overlap + 0.20 * imp + 0.15 * conf
            reason = f"Matched query terms ({', '.join(sorted(overlap_tokens)[:4])})"
            scored.append((score, mem, reason))

            topic_key = f"{mem.get('category', 'context')}:{str((mem.get('attributes') or {}).get('topic', ''))}"
            active_by_topic.setdefault(topic_key, []).append(mem)

        scored.sort(key=lambda x: x[0], reverse=True)
        selected = scored[:limit]

        # Contradiction check among selected memories sharing a non-empty topic key
        for topic_key, group in active_by_topic.items():
            if not topic_key.endswith(":") and len({g["content"] for g in group}) > 1:
                warnings.append(
                    f"Conflicting memories exist for {topic_key}; both are preserved for transparency."
                )

        context_lines: list[str] = []
        used_memories: list[dict[str, Any]] = []
        for score, mem, reason in selected:
            sanitized = _sanitize_memory_text(mem["content"])
            origin_label = (
                "inferred"
                if mem.get("memory_type") == "derived" or mem.get("source_type") == "inferred"
                else "user-provided"
            )
            stale_warning = ""
            if mem.get("valid_until") and _parse_iso_date(mem["valid_until"]) < today:
                stale_warning = f"Expired/ended on {mem['valid_until']}"
            context_lines.append(
                f"[{mem['category']} | {origin_label}] {sanitized}"
            )
            used_memories.append(
                {
                    "memory_id": mem["id"],
                    "category": mem["category"],
                    "memory_type": mem.get("memory_type", "explicit"),
                    "origin": origin_label,
                    "confidence": float(mem.get("confidence", 1.0)),
                    "relevance_score": round(score, 3),
                    "reason": reason,
                    "stale_warning": stale_warning,
                    "source_type": mem.get("source_type", "user"),
                    "source_ref": mem.get("source_ref", ""),
                }
            )

        return {
            "context_lines": context_lines,
            "used_memories": used_memories,
            "warnings": warnings,
        }

    def retrieve_relevant(self, user_id: str, query: str, limit: int = 5) -> list[str]:
        """Backward-compatible wrapper returning formatted relevant memory lines."""
        res = self.select_relevant_context(user_id=user_id, query=query, limit=limit)
        return res["context_lines"]

    def update_memory(self, user_id: str, memory_id: str, new_content: str) -> None:
        with self.db._connect() as conn:
            conn.execute(
                "UPDATE memories SET content = ?, updated_at = ? WHERE id = ? AND user_id = ?;",
                (new_content.strip(), self._now_iso(), memory_id, user_id),
            )

    def delete_memory(self, user_id: str, memory_id: str) -> None:
        with self.db._connect() as conn:
            conn.execute("DELETE FROM memories WHERE id = ? AND user_id = ?;", (memory_id, user_id))

    def delete_memory_privacy(self, user_id: str, memory_id: str) -> dict[str, Any]:
        """
        Privacy deletion for a memory: removes primary memory, any derived memories
        referencing it, personal_context_edges, resource_permissions, and lineage_edges.
        """
        self.get_memory(user_id=user_id, memory_id=memory_id, require_owner=True)
        with self.db._connect() as conn:
            derived_rows = conn.execute(
                """
                SELECT id FROM memories
                WHERE user_id = ? AND (source_ref = ? OR source_ref = ?)
                """,
                (user_id, memory_id, f"supersedes:{memory_id}"),
            ).fetchall()
            target_ids = [memory_id] + [r["id"] for r in derived_rows]

            deleted_edges = 0
            deleted_perms = 0
            for tid in target_ids:
                c1 = conn.execute(
                    "DELETE FROM personal_context_edges WHERE owner_id = ? AND provenance_id = ?",
                    (user_id, tid),
                )
                deleted_edges += int(c1.rowcount or 0)
                c2 = conn.execute(
                    "DELETE FROM resource_permissions WHERE owner_id = ? AND resource_type = 'memory' AND resource_id = ?",
                    (user_id, tid),
                )
                deleted_perms += int(c2.rowcount or 0)
                conn.execute(
                    "DELETE FROM lineage_edges WHERE user_id = ? AND (source_id = ? OR derived_id = ?)",
                    (user_id, tid, tid),
                )
                conn.execute(
                    "DELETE FROM memories WHERE id = ? AND user_id = ?",
                    (tid, user_id),
                )
            conn.commit()
        return {
            "deleted_memory_ids": target_ids,
            "deleted_context_edges": deleted_edges,
            "deleted_permissions": deleted_perms,
            "mode": "privacy",
        }

    # --- Lightweight Relational Personal Context Graph ---

    def add_context_edge(
        self,
        owner_id: str,
        subject_type: str,
        subject_name: str,
        predicate: str,
        object_type: str,
        object_name: str,
        provenance_type: str = "user",
        provenance_id: str = "",
        tenant_id: str = "",
        access_scope: str = "personal",
        valid_from: str = "",
        valid_until: str = "",
    ) -> str:
        if not owner_id:
            raise PermissionError("owner_id is required")
        edge_id = f"pce-{uuid.uuid4().hex[:12]}"
        now = self._now_iso()
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO personal_context_edges (
                    id, owner_id, tenant_id, access_scope,
                    subject_type, subject_name, predicate, object_type, object_name,
                    provenance_type, provenance_id, valid_from, valid_until, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (
                    edge_id,
                    owner_id,
                    tenant_id or f"tenant-{owner_id}",
                    access_scope,
                    subject_type,
                    subject_name.strip(),
                    predicate.strip(),
                    object_type,
                    object_name.strip(),
                    provenance_type,
                    provenance_id,
                    valid_from,
                    valid_until,
                    now,
                ),
            )
            conn.commit()
        return edge_id

    def list_context_edges(self, owner_id: str) -> list[dict[str, Any]]:
        if not owner_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM personal_context_edges WHERE owner_id = ? ORDER BY created_at DESC",
                (owner_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        d = dict(row)
        try:
            d["attributes"] = json.loads(d.get("attributes_json") or "{}")
        except Exception:
            d["attributes"] = {}
        return d
