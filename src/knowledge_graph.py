"""
Knowledge Graph & Graph RAG Engine for Tattva (Phase G + Phase 2 Isolation).

Maintains entities and typed relationships with explicit scope ('public', 'org', 'private'),
owner_id isolation, and evidence provenance (source_document, page_number, verified).
"""

import json
import os
import re
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

from config import Config
from src.text_chunker import DocumentChunk
from src.utils import interprocess_lock

ALLOWED_RELATIONS = {
    "REQUIRES",
    "ISSUED_BY",
    "GOVERNED_BY",
    "RELATED_TO",
    "APPLIES_TO",
    "EXPIRES_ON",
    "DEPENDS_ON",
    "SUPERSEDES",
    "BELONGS_TO",
}


@dataclass
class GraphEdge:
    """A directed relationship between two entities with provenance and isolation."""

    source: str
    source_type: str
    relation: str
    target: str
    target_type: str
    source_document: str
    page_number: int
    verified: bool = False
    scope: str = "public"  # "public" | "org" | "private"
    owner_id: str = ""
    doc_id: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class KnowledgeGraphStore:
    """Local JSON-persisted Knowledge Graph with strict public/private isolation."""

    GRAPH_FILENAME = "knowledge_graph.json"
    _locks_guard = threading.Lock()
    _path_locks: dict[Path, threading.Lock] = {}

    @classmethod
    def _get_path_lock(cls, path: Path) -> threading.Lock:
        resolved = path.resolve()
        with cls._locks_guard:
            if resolved not in cls._path_locks:
                cls._path_locks[resolved] = threading.Lock()
            return cls._path_locks[resolved]

    def __init__(self, store_dir: Path = Config.VECTORSTORE_DIR) -> None:
        self.store_dir = Path(store_dir)
        self.graph_path = self.store_dir / self.GRAPH_FILENAME
        self.lock_path = self.store_dir / ".knowledge_graph.lock"
        self.edges: list[GraphEdge] = []
        self._edge_keys: set[tuple[str, str, str, str, str, str]] = set()
        self._deleted_keys: set[tuple[str, str, str, str, str, str]] = set()
        self._loaded_mtime_ns: int = 0

    @staticmethod
    def _edge_key(edge: GraphEdge) -> tuple[str, str, str, str, str, str]:
        return (
            edge.source.lower(),
            edge.relation,
            edge.target.lower(),
            edge.source_document,
            edge.scope,
            edge.owner_id,
        )

    def add_edge(self, edge: GraphEdge) -> bool:
        if edge.relation not in ALLOWED_RELATIONS:
            raise ValueError(f"Unsupported relation '{edge.relation}'.")
        if edge.scope == "private" and not edge.owner_id:
            raise ValueError("Private graph edges must specify a non-empty owner_id.")
        key = self._edge_key(edge)
        if key in self._edge_keys:
            return False
        self.edges.append(edge)
        self._edge_keys.add(key)
        return True

    def extract_from_chunks(
        self,
        chunks: list[DocumentChunk],
        scope: Optional[str] = None,
        owner_id: str = "",
    ) -> int:
        """Extract candidate entities & relationships with scope and owner isolation."""
        added = 0
        for ch in chunks:
            effective_scope = scope or ("public" if ch.source_type == "official" else "private")
            if effective_scope == "private" and not owner_id:
                raise ValueError("owner_id is required when extracting private graph edges.")

            service = ch.topic or ch.document_name
            if ch.government_department:
                if self.add_edge(
                    GraphEdge(
                        source=service,
                        source_type="Service",
                        relation="ISSUED_BY",
                        target=ch.government_department,
                        target_type="Department",
                        source_document=ch.document_name,
                        page_number=ch.page_number,
                        verified=(ch.source_type == "official"),
                        scope=effective_scope,
                        owner_id=owner_id if effective_scope == "private" else "",
                        doc_id=ch.doc_id,
                    )
                ):
                    added += 1

            for form_match in re.findall(r"\b(Form\s+[0-9]+[A-Z]?)\b", ch.text, flags=re.IGNORECASE):
                if self.add_edge(
                    GraphEdge(
                        source=service,
                        source_type="Service",
                        relation="REQUIRES",
                        target=form_match.title(),
                        target_type="Document",
                        source_document=ch.document_name,
                        page_number=ch.page_number,
                        verified=False,
                        scope=effective_scope,
                        owner_id=owner_id if effective_scope == "private" else "",
                        doc_id=ch.doc_id,
                    )
                ):
                    added += 1
        return added

    def query_related(
        self,
        query: str,
        limit: int = 8,
        allowed_scopes: Optional[set[str]] = None,
        owner_id: Optional[str] = None,
    ) -> list[GraphEdge]:
        """
        Retrieve graph edges matching `query`, strictly enforcing scope and owner_id.
        Private edges are never returned unless `owner_id` matches `edge.owner_id`.
        """
        q_tokens = {t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(t) > 2}
        if not q_tokens:
            return []

        scopes = allowed_scopes if allowed_scopes is not None else {"public", "org"}
        scored: list[tuple[int, GraphEdge]] = []

        for edge in self.edges:
            if edge.scope not in scopes:
                continue
            if edge.scope == "private":
                if not owner_id or edge.owner_id != owner_id:
                    continue

            edge_text = f"{edge.source} {edge.target} {edge.source_document}".lower()
            hits = sum(1 for tok in q_tokens if tok in edge_text)
            if hits > 0:
                scored.append((hits, edge))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [e for _, e in scored[:limit]]

    def delete_document_edges(
        self,
        document_name: str,
        owner_id: str,
        scope: str = "private",
        doc_id: str = "",
    ) -> int:
        """Delete graph edges belonging to `document_name` (or `doc_id`) owned by `owner_id`."""
        if scope == "private" and not owner_id:
            raise PermissionError("owner_id is required to delete private graph edges.")
        if scope != "private":
            raise PermissionError("Public/org graph edges can only be removed via admin rebuild.")

        before = len(self.edges)
        kept: list[GraphEdge] = []
        for e in self.edges:
            matches_doc = (doc_id and e.doc_id == doc_id) or (e.source_document == document_name)
            if matches_doc and e.scope == "private" and e.owner_id == owner_id:
                self._deleted_keys.add(self._edge_key(e))
            else:
                kept.append(e)
        self.edges = kept
        self._edge_keys = {self._edge_key(e) for e in self.edges}
        return before - len(self.edges)

    def save(self) -> None:
        """Cross-process & thread-safe atomic merge-and-save."""
        self.store_dir.mkdir(parents=True, exist_ok=True)
        with interprocess_lock(self.lock_path):
            if self.graph_path.exists():
                try:
                    with open(self.graph_path, "r", encoding="utf-8") as f:
                        disk_raw = json.load(f)
                    for item in disk_raw:
                        if "scope" not in item:
                            item["scope"] = "public" if item.get("verified", False) else "private"
                        if "owner_id" not in item:
                            item["owner_id"] = ""
                        if "doc_id" not in item:
                            item["doc_id"] = ""
                        disk_edge = GraphEdge(**item)
                        key = self._edge_key(disk_edge)
                        if key not in self._edge_keys and key not in self._deleted_keys:
                            self.edges.append(disk_edge)
                            self._edge_keys.add(key)
                except Exception:
                    pass

            tmp_path = self.store_dir / f"{self.GRAPH_FILENAME}.tmp.{os.getpid()}.{threading.get_ident()}"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump([e.to_dict() for e in self.edges], f, ensure_ascii=False, indent=2)
            for attempt in range(5):
                try:
                    os.replace(tmp_path, self.graph_path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02 * (attempt + 1))
            self._deleted_keys.clear()
            self._loaded_mtime_ns = self.graph_path.stat().st_mtime_ns

    def _load_unlocked(self) -> bool:
        if not self.graph_path.exists():
            return False
        with open(self.graph_path, "r", encoding="utf-8") as f:
            raw = json.load(f)

        migrated: list[GraphEdge] = []
        for item in raw:
            if "scope" not in item:
                item["scope"] = "public" if item.get("verified", False) else "private"
            if "owner_id" not in item:
                item["owner_id"] = ""
            if "doc_id" not in item:
                item["doc_id"] = ""
            migrated.append(GraphEdge(**item))

        self.edges = migrated
        self._edge_keys = {self._edge_key(e) for e in self.edges}
        self._loaded_mtime_ns = self.graph_path.stat().st_mtime_ns
        return True

    def load(self) -> bool:
        if not self.graph_path.exists():
            return False
        with interprocess_lock(self.lock_path):
            return self._load_unlocked()

    def reload_if_stale(self) -> bool:
        """Reload `knowledge_graph.json` from disk under lock if modified by another process."""
        with interprocess_lock(self.lock_path):
            if not self.graph_path.exists():
                if self.edges:
                    self.edges = []
                    self._edge_keys = set()
                    self._loaded_mtime_ns = 0
                    return True
                return False

            disk_mtime = self.graph_path.stat().st_mtime_ns
            if disk_mtime != self._loaded_mtime_ns:
                return self._load_unlocked()
            return False
