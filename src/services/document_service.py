"""
Document & Ingestion Service (Phase 5).

Framework-independent service wrapping PDF validation, safe UUID-named upload
storage, `DocumentIntelligenceEngine`, `FAISSVectorStore`, `KnowledgeGraphStore`,
`LineageManager`, and durable `BackgroundJobManager`.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import Config
from src.database import ConversationDatabase
from src.document_intelligence import DocumentIntelligenceEngine
from src.document_loader import load_pdf_file
from src.embeddings import EmbeddingManager
from src.jobs import BackgroundJobManager
from src.knowledge_graph import KnowledgeGraphStore
from src.lineage import LineageManager
from src.storage_coordinator import storage_mutation
from src.text_chunker import chunk_pages
from src.vector_store import FAISSVectorStore

MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_doc_row(row: dict[str, Any]) -> dict[str, Any]:
    """Strip internal filesystem paths before returning document metadata to callers."""
    clean = dict(row)
    clean.pop("file_path", None)
    return clean


class DocumentService:
    """Shared document lifecycle, ingestion, analysis, and deletion service."""

    def __init__(
        self,
        db: ConversationDatabase,
        vector_store: FAISSVectorStore | None = None,
        kg: KnowledgeGraphStore | None = None,
        embedder: EmbeddingManager | None = None,
        job_manager: BackgroundJobManager | None = None,
        upload_dir: Path = Config.UPLOADED_DOCS_DIR,
    ) -> None:
        self.db = db
        self.vector_store = vector_store
        self.kg = kg
        self.embedder = embedder or EmbeddingManager(
            model_name=Config.EMBEDDING_MODEL,
            backend=Config.EMBEDDING_BACKEND,
        )
        self.jobs = job_manager or BackgroundJobManager(db)
        self.lineage = LineageManager(db)
        self.intel = DocumentIntelligenceEngine()
        self.upload_dir = Path(upload_dir)

    def _validate_pdf_bytes(self, filename: str, raw_bytes: bytes) -> str:
        safe_name = Path(filename or "document.pdf").name
        if not safe_name.lower().endswith(".pdf"):
            raise ValueError("Only PDF files (.pdf) are supported.")
        if not raw_bytes:
            raise ValueError("Uploaded file is empty.")
        if len(raw_bytes) > MAX_UPLOAD_BYTES:
            raise ValueError(f"File exceeds maximum allowed size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
        if not raw_bytes.lstrip().startswith(b"%PDF-"):
            raise ValueError("Invalid PDF file header.")
        return safe_name

    def upload_and_ingest(
        self,
        user_id: str,
        filename: str,
        raw_bytes: bytes,
        tenant_id: str = "",
        scope: str = "private",
        is_admin: bool = False,
        run_async: bool = False,
    ) -> dict[str, Any]:
        """
        Validate, safely store under `<uuid>.pdf`, register in SQLite, and ingest
        via durable `BackgroundJobManager`.
        """
        if not user_id:
            raise PermissionError("Authentication required")
        if scope == "public" and not is_admin:
            raise PermissionError("Only administrators may upload public documents.")
        if scope not in ("private", "public"):
            raise ValueError("Invalid scope; expected 'private' or 'public'.")

        safe_name = self._validate_pdf_bytes(filename, raw_bytes)
        file_hash = hashlib.sha256(raw_bytes).hexdigest()
        doc_id = f"doc-{uuid.uuid4().hex[:12]}"

        with storage_mutation(self.db.db_path, "document_upload_registration"):
            user_dir = self.upload_dir / user_id
            user_dir.mkdir(parents=True, exist_ok=True)
            storage_path = user_dir / f"{uuid.uuid4().hex}.pdf"
            storage_path.write_bytes(raw_bytes)

            now = _now_iso()
            with self.db._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO documents (
                        id, owner_id, tenant_id, scope, source_type,
                        document_name, file_name, file_hash,
                        category, jurisdiction, authority_level,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, 'user_uploaded', ?, ?, ?, 'general', 'India', 3, ?)
                    """,
                    (
                        doc_id,
                        user_id,
                        tenant_id or f"tenant-{user_id}",
                        scope,
                        safe_name,
                        storage_path.name,
                        file_hash,
                        now,
                    ),
                )
                conn.commit()

            payload = {
                "doc_id": doc_id,
                "user_id": user_id,
                "tenant_id": tenant_id or f"tenant-{user_id}",
                "scope": scope,
                "file_name": safe_name,
                "file_path": str(storage_path),
            }

            def _ingest_handler(job_payload: dict[str, Any]) -> dict[str, Any]:
                return self._execute_ingest(job_payload)

            if run_async:
                job, _ = self.jobs.submit_and_run_async(
                    job_type="document_ingest",
                    owner_id=user_id,
                    handler_fn=_ingest_handler,
                    payload=payload,
                    tenant_id=tenant_id,
                    idempotency_key=f"ingest:{doc_id}:{file_hash}",
                )
                return {
                    "document": self.get_document(user_id=user_id, doc_id=doc_id),
                    "job": job,
                }

            job, _ = self.jobs.submit_job(
                job_type="document_ingest",
                owner_id=user_id,
                payload=payload,
                tenant_id=tenant_id,
                idempotency_key=f"ingest:{doc_id}:{file_hash}",
            )
        finished_job = self.jobs.run_job(job["id"], owner_id=user_id, handler_fn=_ingest_handler)
        if finished_job["status"] == "failed":
            raise RuntimeError(finished_job["error_message"] or "Document ingestion failed")

        return {
            "document": self.get_document(user_id=user_id, doc_id=doc_id),
            "job": finished_job,
            "analysis": finished_job.get("result", {}).get("analysis", {}),
        }

    def _execute_ingest(self, payload: dict[str, Any]) -> dict[str, Any]:
        with storage_mutation(self.db.db_path, "document_ingestion"):
            return self._execute_ingest_locked(payload)

    def _execute_ingest_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        doc_id = payload["doc_id"]
        user_id = payload["user_id"]
        scope = payload.get("scope", "private")
        file_name = payload["file_name"]
        file_path = Path(payload["file_path"])

        load_res = load_pdf_file(file_path, source_type="user_uploaded")
        if getattr(load_res, "errors", None) and not getattr(load_res, "pages", None):
            raise RuntimeError("; ".join(load_res.errors))
        pages = load_res.pages
        if not pages:
            raise RuntimeError("No readable text pages extracted from PDF.")
        for p in pages:
            p.document_name = file_name
            p.doc_id = doc_id

        analysis = self.intel.analyze_pages(pages)
        chunks = chunk_pages(pages)
        for ch in chunks:
            ch.owner_id = user_id
            ch.scope = scope
            ch.doc_id = doc_id
            ch.document_name = file_name

        chunks_indexed = 0
        if self.vector_store is not None and chunks:
            self.vector_store.reload_if_stale()
            embeddings = self.embedder.embed_texts([c.text for c in chunks])
            chunks_indexed = self.vector_store.add_chunks(
                chunks, embeddings, skip_duplicates=True
            )
            self.vector_store.save()

        edges_added = 0
        if self.kg is not None and chunks:
            self.kg.reload_if_stale()
            edges_added = self.kg.extract_from_chunks(chunks, scope=scope, owner_id=user_id)
            if edges_added:
                self.kg.save()

        expiry_val = analysis.confirmed_expiry_date.value if analysis.confirmed_expiry_date else ""
        effective_val = analysis.confirmed_effective_date.value if analysis.confirmed_effective_date else ""
        pub_val = analysis.confirmed_publication_date.value if analysis.confirmed_publication_date else ""
        analysis_dict = analysis.to_dict() if hasattr(analysis, "to_dict") else {
            "document_name": file_name,
            "category": analysis.category,
            "total_pages": analysis.total_pages,
            "summary": analysis.summary,
            "expiry_date": expiry_val,
            "effective_date": effective_val,
            "publication_date": pub_val,
        }

        with self.db._connect() as conn:
            conn.execute(
                """
                UPDATE documents
                SET category = ?,
                    expiry_date = ?,
                    effective_date = ?,
                    publication_date = ?,
                    extracted_summary = ?,
                    extracted_facts_json = ?
                WHERE id = ? AND owner_id = ?
                """,
                (
                    analysis.category,
                    expiry_val,
                    effective_val,
                    pub_val,
                    analysis.summary,
                    json.dumps(analysis_dict, ensure_ascii=False),
                    doc_id,
                    user_id,
                ),
            )
            conn.commit()

        return {
            "doc_id": doc_id,
            "chunks_indexed": chunks_indexed,
            "edges_added": edges_added,
            "analysis": analysis_dict,
        }

    def list_documents(
        self, user_id: str, include_public: bool = True, tenant_id: str = ""
    ) -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            if include_public:
                if tenant_id:
                    rows = conn.execute(
                        """
                        SELECT * FROM documents
                        WHERE (owner_id = ? AND (tenant_id = '' OR tenant_id = ?))
                           OR scope = 'public'
                        ORDER BY created_at DESC
                        """,
                        (user_id, tenant_id),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT * FROM documents
                        WHERE owner_id = ? OR scope = 'public'
                        ORDER BY created_at DESC
                        """,
                        (user_id,),
                    ).fetchall()
            else:
                if tenant_id:
                    rows = conn.execute(
                        """
                        SELECT * FROM documents
                        WHERE owner_id = ? AND (tenant_id = '' OR tenant_id = ?)
                        ORDER BY created_at DESC
                        """,
                        (user_id, tenant_id),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT * FROM documents
                        WHERE owner_id = ?
                        ORDER BY created_at DESC
                        """,
                        (user_id,),
                    ).fetchall()
        return [_sanitize_doc_row(dict(r)) for r in rows]

    def get_document(self, user_id: str, doc_id: str, tenant_id: str = "") -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE id = ?",
                (doc_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Document {doc_id} not found")
        if row["scope"] != "public":
            if row["owner_id"] != user_id:
                raise PermissionError("Not authorized to access this document")
            if tenant_id and row["tenant_id"] and row["tenant_id"] != tenant_id:
                raise PermissionError("Not authorized to access this tenant document")
        return _sanitize_doc_row(dict(row))

    def get_document_analysis(self, user_id: str, doc_id: str, tenant_id: str = "") -> dict[str, Any]:
        doc = self.get_document(user_id=user_id, doc_id=doc_id, tenant_id=tenant_id)
        summary_raw = doc.get("extracted_facts_json") or "{}"
        try:
            analysis = json.loads(summary_raw)
        except Exception:
            analysis = {}
        return {
            "doc_id": doc_id,
            "document_name": doc.get("document_name", ""),
            "category": doc.get("category", "general"),
            "expiry_date": doc.get("expiry_date", ""),
            "effective_date": doc.get("effective_date", ""),
            "publication_date": doc.get("publication_date", ""),
            "analysis": analysis,
        }

    def delete_document(
        self,
        user_id: str,
        doc_id: str,
        mode: str = "standard",
        session_cache: dict[str, Any] | None = None,
        run_async: bool = False,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        doc = self.get_document(user_id=user_id, doc_id=doc_id, tenant_id=tenant_id)
        if doc["owner_id"] != user_id:
            raise PermissionError("Only the document owner can delete this document")

        def _delete_handler(_payload: dict[str, Any]) -> dict[str, Any]:
            report = self.lineage.delete_document(
                user_id=user_id,
                doc_id=doc_id,
                mode=mode,
                vector_store=self.vector_store,
                kg=self.kg,
                upload_dir=self.upload_dir,
                session_cache=session_cache,
            )
            report_dict = report.to_dict() if hasattr(report, "to_dict") else vars(report)
            errors = report_dict.get("errors") or []
            if errors:
                raise RuntimeError(f"Incomplete deletion: {'; '.join(str(e) for e in errors)}")
            if mode == "privacy" and report_dict.get("residual_found"):
                raise RuntimeError("Privacy deletion verification detected residual data")
            return report_dict

        if run_async:
            job, _ = self.jobs.submit_and_run_async(
                job_type=f"document_delete_{mode}",
                owner_id=user_id,
                handler_fn=_delete_handler,
                payload={"doc_id": doc_id, "mode": mode},
                tenant_id=tenant_id,
                idempotency_key=f"delete:{mode}:{doc_id}",
            )
            return {"job": job}

        job, _ = self.jobs.submit_job(
            job_type=f"document_delete_{mode}",
            owner_id=user_id,
            payload={"doc_id": doc_id, "mode": mode},
            tenant_id=tenant_id,
            idempotency_key=f"delete:{mode}:{doc_id}",
        )
        finished = self.jobs.run_job(
            job["id"], owner_id=user_id, handler_fn=_delete_handler, tenant_id=tenant_id
        )
        if finished["status"] == "failed":
            raise RuntimeError(finished["error_message"] or "Document deletion failed")
        return {
            "job": finished,
            "report": finished.get("result", {}),
        }

    def get_job(self, user_id: str, job_id: str, tenant_id: str = "") -> dict[str, Any]:
        job = self.jobs.get_job(job_id=job_id, owner_id=user_id, tenant_id=tenant_id)
        if job is None:
            raise LookupError(f"Job {job_id} not found")
        return job

    def list_jobs(
        self,
        user_id: str,
        status: str | None = None,
        limit: int = 50,
        tenant_id: str = "",
    ) -> list[dict[str, Any]]:
        jobs = self.jobs.list_jobs(owner_id=user_id, status=status, limit=limit)
        if tenant_id:
            jobs = [j for j in jobs if not j.get("tenant_id") or j.get("tenant_id") == tenant_id]
        return jobs
