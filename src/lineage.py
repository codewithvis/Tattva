"""
Generalized Multi-Source Document Data Lineage & Privacy Deletion (Phase 2.1).

Supports:
- Many-to-many source-to-derived relationships (`lineage_edges` + `document_lineage`)
- Indirect dependency traversal (e.g. document -> situation -> workflow -> task)
- Owner-verified lineage creation & historical provenance queries
- Standard vs. Privacy deletion with multi-source preservation, idempotency,
  partial-failure reporting, and post-deletion residual verification.
"""

from collections import deque
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Optional
import uuid

from config import Config
from src.database import ConversationDatabase
from src.knowledge_graph import KnowledgeGraphStore
from src.storage_coordinator import storage_mutation
from src.vector_store import FAISSVectorStore


@dataclass
class DeletionReport:
    """Auditable report produced by standard or privacy document deletion."""

    doc_id: str
    user_id: str
    mode: str  # "standard" | "privacy"
    document_found: bool = False
    vectors_removed: int = 0
    graph_edges_removed: int = 0
    pdf_removed: bool = False
    situations_removed: int = 0
    workflows_removed: int = 0
    memories_removed: int = 0
    notifications_removed: int = 0
    messages_redacted: int = 0
    segments_redacted: int = 0
    lineage_records_removed: int = 0
    preserved_shared_derived: int = 0
    residual_verified_clean: bool = False
    errors: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return len(self.errors) == 0

    def to_dict(self) -> dict:
        return asdict(self)


class LineageManager:
    """Manages generalized multi-source provenance and cascading deletion."""

    def __init__(self, db: ConversationDatabase) -> None:
        self.db = db

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _verify_source_ownership(self, conn, user_id: str, source_type: str, source_id: str) -> None:
        if source_type == "document":
            row = conn.execute(
                "SELECT owner_id, scope FROM documents WHERE id = ?;", (source_id,)
            ).fetchone()
            if row is not None and row["scope"] == "private" and row["owner_id"] != user_id:
                raise PermissionError("Cannot create lineage link for another user's private document.")
        elif source_type == "situation":
            row = conn.execute(
                "SELECT user_id FROM situations WHERE id = ?;", (source_id,)
            ).fetchone()
            if row is not None and row["user_id"] != user_id:
                raise PermissionError("Cannot create lineage link for another user's situation.")

    def record_link(
        self,
        user_id: str,
        source_type: str,
        source_id: str,
        derived_type: str,
        derived_id: str,
    ) -> None:
        """
        Idempotently record a directed provenance edge:
        `(source_type, source_id) -> (derived_type, derived_id)` for `user_id`.
        """
        if not user_id or not source_id or not derived_id:
            return
        now = self._now_iso()
        with self.db._connect() as conn:
            self._verify_source_ownership(conn, user_id, source_type, str(source_id))
            conn.execute(
                """
                INSERT OR IGNORE INTO lineage_edges
                (user_id, source_type, source_id, derived_type, derived_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (user_id, source_type, str(source_id), derived_type, str(derived_id), now),
            )
            if source_type == "document":
                conn.execute(
                    """
                    INSERT OR IGNORE INTO document_lineage
                    (user_id, doc_id, derived_type, derived_id, created_at)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (user_id, str(source_id), derived_type, str(derived_id), now),
                )

    def record_derivation(
        self,
        user_id: str,
        doc_id: str,
        derived_type: str,
        derived_id: str,
    ) -> None:
        """Convenience wrapper for direct document -> derived_record lineage."""
        self.record_link(user_id, "document", doc_id, derived_type, derived_id)

    def record_segment_provenance(
        self,
        user_id: str,
        source_doc_id: str,
        derived_type: str,
        derived_id: str,
        segment_text: str,
    ) -> None:
        """
        Record claim/segment-level provenance so shared derived records can
        redact sensitive text from a deleted source without losing surviving sources.
        """
        clean_seg = (segment_text or "").strip()
        if not user_id or not source_doc_id or not derived_id or not clean_seg:
            return
        with self.db._connect() as conn:
            self._verify_source_ownership(conn, user_id, "document", str(source_doc_id))
            conn.execute(
                """
                INSERT OR IGNORE INTO derived_segments
                (user_id, source_doc_id, derived_type, derived_id, segment_text, created_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (user_id, str(source_doc_id), derived_type, str(derived_id), clean_seg, self._now_iso()),
            )

    def record_chat_turn_lineage(
        self,
        user_id: str,
        cited_doc_ids: list[str],
        assistant_message_id: Optional[int] = None,
        situation_id: str = "",
        workflow_id: str = "",
    ) -> int:
        """
        Idempotently record multi-source lineage for a chat turn and its derived
        situation/workflow records. Returns the number of links recorded.
        """
        unique_docs = list(dict.fromkeys(d for d in cited_doc_ids if d))
        links_added = 0

        for did in unique_docs:
            if assistant_message_id is not None:
                self.record_link(user_id, "document", did, "message", str(assistant_message_id))
                links_added += 1
            if situation_id:
                self.record_link(user_id, "document", did, "situation", situation_id)
                links_added += 1
            if workflow_id:
                self.record_link(user_id, "document", did, "workflow", workflow_id)
                links_added += 1

        if situation_id and workflow_id:
            self.record_link(user_id, "situation", situation_id, "workflow", workflow_id)
            links_added += 1

        return links_added

    def enqueue_pending_chat_lineage(
        self,
        user_id: str,
        cited_doc_ids: list[str],
        assistant_message_id: Optional[int] = None,
        situation_id: str = "",
        workflow_id: str = "",
        error_msg: str = "",
    ) -> str:
        """Persist incomplete chat lineage in `pending_lineage` for safe idempotent recovery."""
        pid = str(uuid.uuid4())
        now = self._now_iso()
        payload = json.dumps(
            {
                "cited_doc_ids": list(dict.fromkeys(d for d in cited_doc_ids if d)),
                "assistant_message_id": assistant_message_id,
                "situation_id": situation_id,
                "workflow_id": workflow_id,
            }
        )
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_lineage (id, user_id, payload_json, status, attempts, last_error, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', 1, ?, ?, ?);
                """,
                (pid, user_id, payload, (error_msg or "")[:300], now, now),
            )
        return pid

    def has_incomplete_lineage(self, user_id: str) -> bool:
        """Return True if `user_id` has unrecovered pending lineage records."""
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM pending_lineage WHERE user_id = ? AND status = 'pending' LIMIT 1;",
                (user_id,),
            ).fetchone()
        return row is not None

    def recover_pending_lineage(self, user_id: str) -> int:
        """
        Idempotently retry all pending lineage records for `user_id`.
        Returns the number of pending records successfully recovered.
        """
        with self.db._connect() as conn:
            rows = conn.execute(
                "SELECT id, payload_json, attempts FROM pending_lineage WHERE user_id = ? AND status = 'pending';",
                (user_id,),
            ).fetchall()

        recovered = 0
        for row in rows:
            pid = row["id"]
            try:
                payload = json.loads(row["payload_json"])
                self.record_chat_turn_lineage(
                    user_id=user_id,
                    cited_doc_ids=payload.get("cited_doc_ids", []),
                    assistant_message_id=payload.get("assistant_message_id"),
                    situation_id=payload.get("situation_id", ""),
                    workflow_id=payload.get("workflow_id", ""),
                )
                with self.db._connect() as conn:
                    conn.execute(
                        "UPDATE pending_lineage SET status = 'completed', updated_at = ? WHERE id = ? AND user_id = ?;",
                        (self._now_iso(), pid, user_id),
                    )
                recovered += 1
            except Exception as exc:
                with self.db._connect() as conn:
                    conn.execute(
                        "UPDATE pending_lineage SET attempts = attempts + 1, last_error = ?, updated_at = ? WHERE id = ? AND user_id = ?;",
                        (str(exc)[:300], self._now_iso(), pid, user_id),
                    )
        return recovered

    def get_lineage(self, user_id: str, doc_id: str) -> list[dict]:
        """Return direct derived records linked to `doc_id` for `user_id`."""
        with self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT derived_type, derived_id, created_at
                FROM lineage_edges
                WHERE user_id = ? AND source_type = 'document' AND source_id = ?;
                """,
                (user_id, doc_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_descendants(
        self, user_id: str, source_type: str, source_id: str
    ) -> list[tuple[str, str]]:
        """BFS traversal returning all direct and indirect (derived_type, derived_id) pairs."""
        visited: set[tuple[str, str]] = set()
        queue: deque[tuple[str, str]] = deque([(source_type, str(source_id))])
        descendants: list[tuple[str, str]] = []

        with self.db._connect() as conn:
            while queue:
                curr_type, curr_id = queue.popleft()
                rows = conn.execute(
                    """
                    SELECT derived_type, derived_id
                    FROM lineage_edges
                    WHERE user_id = ? AND source_type = ? AND source_id = ?;
                    """,
                    (user_id, curr_type, curr_id),
                ).fetchall()
                for r in rows:
                    nxt = (r["derived_type"], r["derived_id"])
                    if nxt not in visited:
                        visited.add(nxt)
                        descendants.append(nxt)
                        queue.append(nxt)
        return descendants

    def get_ancestors(
        self, user_id: str, derived_type: str, derived_id: str
    ) -> list[tuple[str, str]]:
        """Reverse BFS returning all direct and indirect (source_type, source_id) ancestors."""
        visited: set[tuple[str, str]] = set()
        queue: deque[tuple[str, str]] = deque([(derived_type, str(derived_id))])
        ancestors: list[tuple[str, str]] = []

        with self.db._connect() as conn:
            while queue:
                curr_type, curr_id = queue.popleft()
                rows = conn.execute(
                    """
                    SELECT source_type, source_id
                    FROM lineage_edges
                    WHERE user_id = ? AND derived_type = ? AND derived_id = ?;
                    """,
                    (user_id, curr_type, curr_id),
                ).fetchall()
                for r in rows:
                    prev = (r["source_type"], r["source_id"])
                    if prev not in visited:
                        visited.add(prev)
                        ancestors.append(prev)
                        queue.append(prev)
        return ancestors

    def delete_document(
        self,
        user_id: str,
        doc_id: str,
        mode: str = "standard",
        vector_store: Optional[FAISSVectorStore] = None,
        kg: Optional[KnowledgeGraphStore] = None,
        upload_dir: Path = Config.UPLOADED_DOCS_DIR,
        session_cache: Optional[dict] = None,
    ) -> DeletionReport:
        with storage_mutation(self.db.db_path, "document_deletion"):
            return self._delete_document_locked(
                user_id=user_id,
                doc_id=doc_id,
                mode=mode,
                vector_store=vector_store,
                kg=kg,
                upload_dir=upload_dir,
                session_cache=session_cache,
            )

    def _delete_document_locked(
        self,
        user_id: str,
        doc_id: str,
        mode: str = "standard",
        vector_store: Optional[FAISSVectorStore] = None,
        kg: Optional[KnowledgeGraphStore] = None,
        upload_dir: Path = Config.UPLOADED_DOCS_DIR,
        session_cache: Optional[dict] = None,
    ) -> DeletionReport:
        """
        Idempotently delete a user's private document.
        - standard: removes PDF, DB doc row, vectors, private graph edges, and lineage links.
        - privacy: traverses direct + indirect descendants; deletes/redacts records solely
          derived from `doc_id` while preserving records still backed by other active sources.
        """
        if mode not in ("standard", "privacy"):
            raise ValueError(f"Unsupported deletion mode '{mode}'. Use 'standard' or 'privacy'.")
        if not user_id:
            raise PermissionError("Authenticated user_id is required for document deletion.")

        if mode == "privacy" and self.has_incomplete_lineage(user_id):
            self.recover_pending_lineage(user_id)
            if self.has_incomplete_lineage(user_id):
                raise RuntimeError(
                    "Cannot complete privacy deletion while pending lineage recovery is incomplete."
                )

        report = DeletionReport(doc_id=doc_id, user_id=user_id, mode=mode)

        with self.db._connect() as conn:
            doc_row = conn.execute(
                "SELECT * FROM documents WHERE id = ?;", (doc_id,)
            ).fetchone()

        if doc_row is not None and doc_row["owner_id"] != user_id:
            raise PermissionError("Access denied: document belongs to a different user.")

        if doc_row is None:
            if mode == "privacy":
                self._purge_privacy_records(user_id, doc_id, "", report)
            report.residual_verified_clean = True
            return report

        report.document_found = True
        doc_name = doc_row["document_name"]
        file_hash = doc_row["file_hash"]
        safe_name = Path(doc_row["file_name"]).name

        # 1. Remove vectors & metadata
        if vector_store is not None:
            try:
                report.vectors_removed = vector_store.delete_document(
                    file_hash, owner_id=user_id, scope="private"
                )
            except Exception as exc:
                report.errors.append(f"Vector deletion failed: {exc}")

        # 2. Remove private Knowledge Graph edges
        if kg is not None:
            try:
                report.graph_edges_removed = kg.delete_document_edges(
                    doc_name, owner_id=user_id, scope="private", doc_id=doc_id
                )
                kg.save()
            except Exception as exc:
                report.errors.append(f"Graph deletion failed: {exc}")

        # 3. Remove original PDF from disk
        try:
            pdf_path = Path(upload_dir) / user_id / safe_name
            if pdf_path.exists():
                pdf_path.unlink()
                report.pdf_removed = True
        except Exception as exc:
            report.errors.append(f"Disk PDF deletion failed: {exc}")

        # 4. Privacy deletion across direct & indirect descendants
        if mode == "privacy":
            self._purge_privacy_records(user_id, doc_id, doc_name, report)

        # 5. Remove SQLite document row, lineage links, and record audit event
        try:
            with self.db._connect() as conn:
                conn.execute(
                    "DELETE FROM documents WHERE id = ? AND owner_id = ?;",
                    (doc_id, user_id),
                )
                c1 = conn.execute(
                    "DELETE FROM document_lineage WHERE user_id = ? AND doc_id = ?;",
                    (user_id, doc_id),
                )
                c2 = conn.execute(
                    "DELETE FROM lineage_edges WHERE user_id = ? AND ((source_type = 'document' AND source_id = ?) OR (derived_type = 'document' AND derived_id = ?));",
                    (user_id, doc_id, doc_id),
                )
                report.lineage_records_removed += c1.rowcount + c2.rowcount
                conn.execute(
                    """
                    INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details_json, created_at)
                    VALUES (?, ?, 'document', ?, ?, ?);
                    """,
                    (
                        user_id,
                        f"delete_document_{mode}",
                        doc_id,
                        json.dumps(report.to_dict(), ensure_ascii=False),
                        self._now_iso(),
                    ),
                )
        except Exception as exc:
            report.errors.append(f"Database document deletion failed: {exc}")

        if session_cache is not None:
            session_cache.pop("last_doc_analysis", None)

        # 6. Verify no residual private chunks/edges/DB rows remain
        report.residual_verified_clean = self._verify_residual_clean(
            user_id, doc_id, file_hash, doc_name, vector_store, kg
        )
        return report

    def _has_other_document_sources(
        self, conn, user_id: str, derived_type: str, derived_id: str, deleting_doc_id: str
    ) -> bool:
        # Check both direct and indirect ancestor documents via get_ancestors
        ancestors = self.get_ancestors(user_id, derived_type, derived_id)
        for src_type, src_id in ancestors:
            if src_type == "document" and src_id != deleting_doc_id:
                exists = conn.execute(
                    "SELECT 1 FROM documents WHERE id = ? AND owner_id = ?;",
                    (src_id, user_id),
                ).fetchone()
                if exists is not None:
                    return True
        return False

    def _redact_shared_record(
        self,
        conn,
        user_id: str,
        doc_id: str,
        doc_name: str,
        dtype: str,
        did: str,
        segments: list[str],
        report: DeletionReport,
    ) -> None:
        """
        Redact segments attributed to `doc_id` inside a surviving shared derived record.
        Handles exact matches, sensitive identifier/token matches (for paraphrased,
        summarized, or translated text), and conservative full-record reconstruction/redaction
        when provenance is uncertain.
        """
        import re

        redacted_marker = "[REDACTED: Source deleted]"

        # Extract sensitive identifiers (e.g., PAN/alphanumeric IDs, 4+ digit numbers) & content tokens
        sensitive_ids: list[str] = []
        seg_tokens: set[str] = set()
        for seg in segments:
            for id_tok in re.findall(r"\b(?=[A-Za-z0-9]*\d)[A-Za-z0-9\-]{4,}\b", seg):
                sensitive_ids.append(id_tok)
            for tok in re.findall(r"[a-z0-9\u0900-\u097f]{4,}", seg.lower()):
                seg_tokens.add(tok)

        # Fetch surviving sources' segments for safe reconstruction if needed
        surviving_segs = [
            r["segment_text"]
            for r in conn.execute(
                """
                SELECT segment_text FROM derived_segments
                WHERE user_id = ? AND derived_type = ? AND derived_id = ? AND source_doc_id != ?;
                """,
                (user_id, dtype, did, doc_id),
            ).fetchall()
        ]

        def _scrub(text: str) -> tuple[str, int]:
            out = text or ""
            hits = 0
            # 1. Exact segment match
            for seg in segments:
                if seg and seg in out:
                    out = out.replace(seg, redacted_marker)
                    hits += 1
            # 2. Sensitive identifier match (catches paraphrased/translated IDs)
            for sid in sensitive_ids:
                if sid in out:
                    out = out.replace(sid, redacted_marker)
                    hits += 1
            # 3. Sentence-level semantic/token overlap for paraphrased/summarized claims
            if seg_tokens and hits == 0:
                sentences = re.split(r"(?<=[.!?])\s+", out)
                new_sents: list[str] = []
                for sent in sentences:
                    s_toks = set(re.findall(r"[a-z0-9\u0900-\u097f]{4,}", sent.lower()))
                    overlap = len(s_toks & seg_tokens) / max(len(seg_tokens), 1)
                    if s_toks and overlap >= 0.45:
                        new_sents.append(redacted_marker)
                        hits += 1
                    else:
                        new_sents.append(sent)
                out = " ".join(new_sents)
            # 4. Conservative fallback: if uncertainty remains (e.g. translated without IDs),
            # reconstruct from surviving sources' segments or redact conservatively.
            if hits == 0 and (not segments or seg_tokens):
                if surviving_segs:
                    out = " ".join(surviving_segs)
                else:
                    out = redacted_marker
                hits += 1
            return out, hits

        if dtype == "situation":
            row = conn.execute(
                "SELECT title, state_json FROM situations WHERE user_id = ? AND id = ?;",
                (user_id, did),
            ).fetchone()
            if row:
                new_title, h1 = _scrub(row["title"])
                new_state, h2 = _scrub(row["state_json"])
                if h1 + h2 > 0:
                    conn.execute(
                        "UPDATE situations SET title = ?, state_json = ?, updated_at = ? WHERE user_id = ? AND id = ?;",
                        (new_title, new_state, self._now_iso(), user_id, did),
                    )
                    report.segments_redacted += h1 + h2
        elif dtype == "memory":
            row = conn.execute(
                "SELECT content FROM memories WHERE user_id = ? AND id = ?;",
                (user_id, did),
            ).fetchone()
            if row:
                new_content, h = _scrub(row["content"])
                if h > 0:
                    conn.execute(
                        "UPDATE memories SET content = ?, updated_at = ? WHERE user_id = ? AND id = ?;",
                        (new_content, self._now_iso(), user_id, did),
                    )
                    report.segments_redacted += h
        elif dtype == "workflow":
            row = conn.execute(
                "SELECT title FROM workflows WHERE user_id = ? AND id = ?;",
                (user_id, did),
            ).fetchone()
            if row:
                new_title, h = _scrub(row["title"])
                if h > 0:
                    conn.execute(
                        "UPDATE workflows SET title = ?, updated_at = ? WHERE user_id = ? AND id = ?;",
                        (new_title, self._now_iso(), user_id, did),
                    )
                    report.segments_redacted += h
            tasks = conn.execute(
                "SELECT id, title, description FROM workflow_tasks WHERE workflow_id = ?;",
                (did,),
            ).fetchall()
            for t in tasks:
                nt, ht = _scrub(t["title"])
                nd, hd = _scrub(t["description"])
                if ht + hd > 0:
                    conn.execute(
                        "UPDATE workflow_tasks SET title = ?, description = ?, updated_at = ? WHERE id = ?;",
                        (nt, nd, self._now_iso(), t["id"]),
                    )
                    report.segments_redacted += ht + hd
        elif dtype == "notification":
            row = conn.execute(
                "SELECT title, message FROM notifications WHERE user_id = ? AND id = ?;",
                (user_id, did),
            ).fetchone()
            if row:
                nt, ht = _scrub(row["title"])
                nm, hm = _scrub(row["message"])
                if ht + hm > 0:
                    conn.execute(
                        "UPDATE notifications SET title = ?, message = ? WHERE user_id = ? AND id = ?;",
                        (nt, nm, user_id, did),
                    )
                    report.segments_redacted += ht + hm
        elif dtype == "message":
            row = conn.execute(
                "SELECT content, citations_json FROM messages WHERE id = ?;",
                (did,),
            ).fetchone()
            if row:
                new_content, h = _scrub(row["content"])
                try:
                    cits = json.loads(row["citations_json"] or "[]")
                except json.JSONDecodeError:
                    cits = []
                kept_cits = [
                    c for c in cits
                    if c.get("doc_id") != doc_id and (not doc_name or c.get("document_name") != doc_name)
                ]
                if h > 0 or len(kept_cits) != len(cits):
                    conn.execute(
                        "UPDATE messages SET content = ?, citations_json = ? WHERE id = ?;",
                        (new_content, json.dumps(kept_cits, ensure_ascii=False), did),
                    )
                    report.segments_redacted += h
                    report.messages_redacted += 1

    def _purge_privacy_records(
        self,
        user_id: str,
        doc_id: str,
        doc_name: str,
        report: DeletionReport,
    ) -> None:
        try:
            descendants = self.get_descendants(user_id, "document", doc_id)
            with self.db._connect() as conn:
                seg_rows = conn.execute(
                    "SELECT derived_type, derived_id, segment_text FROM derived_segments WHERE user_id = ? AND source_doc_id = ?;",
                    (user_id, doc_id),
                ).fetchall()
                segs_by_target: dict[tuple[str, str], list[str]] = {}
                for sr in seg_rows:
                    segs_by_target.setdefault((sr["derived_type"], sr["derived_id"]), []).append(sr["segment_text"])

                for dtype, did in descendants:
                    if dtype in ("situation", "workflow", "memory", "notification", "message"):
                        if self._has_other_document_sources(conn, user_id, dtype, did, doc_id):
                            report.preserved_shared_derived += 1
                            self._redact_shared_record(
                                conn,
                                user_id,
                                doc_id,
                                doc_name,
                                dtype,
                                did,
                                segs_by_target.get((dtype, did), []),
                                report,
                            )
                            continue

                    if dtype == "situation":
                        c = conn.execute("DELETE FROM situations WHERE user_id = ? AND id = ?;", (user_id, did))
                        report.situations_removed += c.rowcount
                    elif dtype == "workflow":
                        c = conn.execute("DELETE FROM workflows WHERE user_id = ? AND id = ?;", (user_id, did))
                        report.workflows_removed += c.rowcount
                    elif dtype == "memory":
                        c = conn.execute("DELETE FROM memories WHERE user_id = ? AND id = ?;", (user_id, did))
                        report.memories_removed += c.rowcount
                    elif dtype == "notification":
                        c = conn.execute("DELETE FROM notifications WHERE user_id = ? AND id = ?;", (user_id, did))
                        report.notifications_removed += c.rowcount
                    elif dtype == "message":
                        c = conn.execute(
                            """
                            UPDATE messages
                            SET content = '[REDACTED: Source document deleted under privacy mode]',
                                citations_json = '[]',
                                source_doc_id = ''
                            WHERE id = ? AND conversation_id IN (SELECT id FROM conversations WHERE user_id = ?);
                            """,
                            (did, user_id),
                        )
                        report.messages_redacted += c.rowcount

                # Fallback cleanup by source_doc_id & single-source citation doc_name
                report.situations_removed += conn.execute(
                    "DELETE FROM situations WHERE user_id = ? AND source_doc_id = ?;", (user_id, doc_id)
                ).rowcount
                report.workflows_removed += conn.execute(
                    "DELETE FROM workflows WHERE user_id = ? AND source_doc_id = ?;", (user_id, doc_id)
                ).rowcount
                report.memories_removed += conn.execute(
                    "DELETE FROM memories WHERE user_id = ? AND source_doc_id = ?;", (user_id, doc_id)
                ).rowcount
                report.notifications_removed += conn.execute(
                    "DELETE FROM notifications WHERE user_id = ? AND source_doc_id = ?;", (user_id, doc_id)
                ).rowcount

                msg_rows = conn.execute(
                    """
                    SELECT m.id, m.source_doc_id, m.citations_json
                    FROM messages m
                    JOIN conversations c ON m.conversation_id = c.id
                    WHERE c.user_id = ?;
                    """,
                    (user_id,),
                ).fetchall()
                for mr in msg_rows:
                    if self._has_other_document_sources(conn, user_id, "message", str(mr["id"]), doc_id):
                        continue
                    citations_text = mr["citations_json"] or ""
                    if mr["source_doc_id"] == doc_id or (doc_name and doc_name in citations_text):
                        conn.execute(
                            """
                            UPDATE messages
                            SET content = '[REDACTED: Source document deleted under privacy mode]',
                                citations_json = '[]',
                                source_doc_id = ''
                            WHERE id = ?;
                            """,
                            (mr["id"],),
                        )
                        report.messages_redacted += 1

                conn.execute(
                    "DELETE FROM derived_segments WHERE user_id = ? AND source_doc_id = ?;",
                    (user_id, doc_id),
                )
        except Exception as exc:
            report.errors.append(f"Privacy purge failed: {exc}")

    def _verify_residual_clean(
        self,
        user_id: str,
        doc_id: str,
        file_hash: str,
        doc_name: str,
        vector_store: Optional[FAISSVectorStore],
        kg: Optional[KnowledgeGraphStore],
    ) -> bool:
        if vector_store is not None and vector_store.has_file_hash(file_hash, owner_id=user_id, scope="private"):
            return False
        if kg is not None:
            for e in kg.edges:
                if e.scope == "private" and e.owner_id == user_id and (e.doc_id == doc_id or e.source_document == doc_name):
                    return False
        with self.db._connect() as conn:
            row = conn.execute("SELECT 1 FROM documents WHERE id = ? AND owner_id = ?;", (doc_id, user_id)).fetchone()
            if row is not None:
                return False
        return True
