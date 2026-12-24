"""
Vector Store for Tattva (Phase 5 + Phase B Upgrade).

Uses FAISS (IndexFlatIP) when available and permitted by the OS, with an
automatic pure-NumPy cosine-similarity fallback when FAISS native DLLs are
blocked. Supports scope & owner_id filtering for strict knowledge isolation.
"""

import json
import os
from pathlib import Path
import threading
import time
from typing import Optional

import numpy as np

from config import Config
from src.text_chunker import DocumentChunk
from src.utils import interprocess_lock


class VectorStoreError(Exception):
    """Raised when loading, saving, or querying the vector store fails."""


def _try_import_faiss():
    try:
        import faiss
        return faiss
    except Exception:
        return None


class FAISSVectorStore:
    """
    Persistent vector database with JSON metadata, duplicate protection,
    and automatic NumPy fallback when FAISS native DLLs are unavailable.
    """

    INDEX_FILENAME = "index.faiss"
    NUMPY_FILENAME = "vectors.npy"
    METADATA_FILENAME = "metadata.json"
    INFO_FILENAME = "index_info.json"

    def __init__(
        self,
        store_dir: Path = Config.VECTORSTORE_DIR,
        embedding_model: str = Config.EMBEDDING_MODEL,
        backend: str = Config.VECTOR_BACKEND,
    ) -> None:
        self.store_dir = Path(store_dir)
        self.embedding_model = embedding_model
        self.requested_backend = (backend or "auto").lower()

        self.index_path = self.store_dir / self.INDEX_FILENAME
        self.numpy_path = self.store_dir / self.NUMPY_FILENAME
        self.metadata_path = self.store_dir / self.METADATA_FILENAME
        self.info_path = self.store_dir / self.INFO_FILENAME
        self.lock_path = self.store_dir / ".vectorstore.lock"

        self._faiss = _try_import_faiss() if self.requested_backend != "numpy" else None
        if self.requested_backend == "faiss" and self._faiss is None:
            raise VectorStoreError(
                "VECTOR_BACKEND is set to 'faiss', but the faiss native library could not be loaded."
            )
        self.active_backend = "faiss" if self._faiss is not None else "numpy"

        self.index = None
        self.vectors: Optional[np.ndarray] = None
        self.metadata: list[dict] = []
        self._ingested_hashes: set[str] = set()
        self._loaded_mtime_ns: int = 0

    @property
    def total_chunks(self) -> int:
        """Return total number of indexed chunks."""
        return len(self.metadata)

    def is_empty(self) -> bool:
        """Return True if the vector store has no indexed chunks."""
        if not self.metadata:
            return True
        if self.active_backend == "faiss":
            return self.index is None or self.index.ntotal == 0
        return self.vectors is None or self.vectors.shape[0] == 0

    def has_file_hash(
        self,
        file_hash: str,
        owner_id: Optional[str] = None,
        scope: Optional[str] = None,
    ) -> bool:
        """Check whether a document hash is already indexed for the given scope/owner."""
        if scope is None and owner_id is None:
            return file_hash in self._ingested_hashes
        for item in self.metadata:
            if item.get("file_hash") != file_hash:
                continue
            if scope is not None and item.get("scope", "public") != scope:
                continue
            if scope == "private" and owner_id is not None and item.get("owner_id") != owner_id:
                continue
            return True
        return False

    def _init_storage(self, dimension: int) -> None:
        if self.active_backend == "faiss":
            self.index = self._faiss.IndexFlatIP(dimension)
        else:
            self.vectors = np.empty((0, dimension), dtype=np.float32)

    @property
    def _dimension(self) -> Optional[int]:
        if self.active_backend == "faiss":
            return int(self.index.d) if self.index is not None else None
        return int(self.vectors.shape[1]) if self.vectors is not None else None

    def add_chunks(
        self,
        chunks: list[DocumentChunk],
        embeddings: np.ndarray,
        skip_duplicates: bool = True,
        extra_metadata: Optional[dict] = None,
    ) -> int:
        """
        Add chunks and their corresponding embeddings to the vector store.
        """
        if not chunks:
            return 0

        if len(chunks) != embeddings.shape[0]:
            raise VectorStoreError(
                f"Mismatch between chunks ({len(chunks)}) and embeddings ({embeddings.shape[0]})."
            )

        extra = extra_metadata or {}
        target_scope = extra.get("scope", "public")
        target_owner = extra.get("owner_id", "")

        filtered_chunks: list[DocumentChunk] = []
        filtered_indices: list[int] = []
        existing_keys = {
            (
                item.get("chunk_id"),
                item.get("scope", "public"),
                item.get("owner_id", ""),
            )
            for item in self.metadata
        }

        for idx, chunk in enumerate(chunks):
            key = (chunk.chunk_id, target_scope, target_owner)
            if skip_duplicates and (
                self.has_file_hash(chunk.file_hash, owner_id=target_owner, scope=target_scope)
                or key in existing_keys
            ):
                continue
            filtered_chunks.append(chunk)
            filtered_indices.append(idx)

        if not filtered_chunks:
            return 0

        selected_embeddings = np.ascontiguousarray(
            embeddings[filtered_indices], dtype=np.float32
        )
        dimension = int(selected_embeddings.shape[1])

        if self._dimension is None:
            self._init_storage(dimension)
        elif self._dimension != dimension:
            raise VectorStoreError(
                f"Embedding dimension mismatch: index has {self._dimension}, "
                f"but new embeddings have {dimension}."
            )

        if self.active_backend == "faiss":
            self.index.add(selected_embeddings)
        else:
            self.vectors = np.vstack([self.vectors, selected_embeddings])

        for chunk in filtered_chunks:
            meta = chunk.to_metadata()
            if extra_metadata:
                meta.update(extra_metadata)
            self.metadata.append(meta)
            self._ingested_hashes.add(chunk.file_hash)

        return len(filtered_chunks)

    @staticmethod
    def _atomic_replace(tmp_path: Path, target_path: Path) -> None:
        for attempt in range(5):
            try:
                os.replace(tmp_path, target_path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02 * (attempt + 1))

    def _save_unlocked(self) -> None:
        """Internal atomic save; caller must hold `self.lock_path`."""
        if self._dimension is None:
            raise VectorStoreError("Cannot save an uninitialized vector index.")

        self.store_dir.mkdir(parents=True, exist_ok=True)
        suffix = f".tmp.{os.getpid()}.{threading.get_ident()}"
        try:
            if self.active_backend == "faiss":
                tmp_idx = self.store_dir / f"{self.INDEX_FILENAME}{suffix}"
                self._faiss.write_index(self.index, str(tmp_idx))
                self._atomic_replace(tmp_idx, self.index_path)
            else:
                tmp_npy = self.store_dir / f"{self.NUMPY_FILENAME}{suffix}"
                with open(tmp_npy, "wb") as f:
                    np.save(f, self.vectors)
                self._atomic_replace(tmp_npy, self.numpy_path)

            tmp_meta = self.store_dir / f"{self.METADATA_FILENAME}{suffix}"
            with open(tmp_meta, "w", encoding="utf-8") as f:
                json.dump(self.metadata, f, ensure_ascii=False, indent=2)
            self._atomic_replace(tmp_meta, self.metadata_path)

            tmp_info = self.store_dir / f"{self.INFO_FILENAME}{suffix}"
            with open(tmp_info, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "embedding_model": self.embedding_model,
                        "embedding_version": self.embedding_model,
                        "vector_backend": self.active_backend,
                        "dimension": self._dimension,
                        "total_chunks": len(self.metadata),
                    },
                    f,
                    indent=2,
                )
            self._atomic_replace(tmp_info, self.info_path)
            self._loaded_mtime_ns = self.metadata_path.stat().st_mtime_ns
        except Exception as exc:
            raise VectorStoreError(f"Failed to save vector store: {exc}") from exc

    def save(self) -> None:
        """Persist the vector index, chunk metadata, and model info atomically."""
        with interprocess_lock(self.lock_path):
            self._save_unlocked()

    def _load_unlocked(self) -> bool:
        if not self.metadata_path.exists():
            return False

        has_faiss = self.index_path.exists()
        has_numpy = self.numpy_path.exists()
        if not has_faiss and not has_numpy:
            return False

        try:
            if self.info_path.exists():
                with open(self.info_path, "r", encoding="utf-8") as f:
                    info = json.load(f)
                saved_model = info.get("embedding_model")
                if saved_model and saved_model != self.embedding_model:
                    raise VectorStoreError(
                        f"Embedding model mismatch! Vector store was built with "
                        f"'{saved_model}', but current config uses '{self.embedding_model}'. "
                        "Please re-ingest documents or update EMBEDDING_MODEL."
                    )

            with open(self.metadata_path, "r", encoding="utf-8") as f:
                self.metadata = json.load(f)

            if self.active_backend == "faiss" and has_faiss:
                self.index = self._faiss.read_index(str(self.index_path))
            elif has_numpy:
                self.active_backend = "numpy"
                self.vectors = np.load(str(self.numpy_path))
            else:
                raise VectorStoreError(
                    "Saved FAISS index found, but FAISS native library is unavailable on this host."
                )

            self._ingested_hashes = {
                item["file_hash"] for item in self.metadata if item.get("file_hash")
            }
            self._loaded_mtime_ns = self.metadata_path.stat().st_mtime_ns
            return True
        except VectorStoreError:
            raise
        except Exception as exc:
            raise VectorStoreError(f"Failed to load vector store: {exc}") from exc

    def load(self) -> bool:
        """Load an existing vector index and metadata from disk under lock."""
        if not self.metadata_path.exists():
            return False
        with interprocess_lock(self.lock_path):
            return self._load_unlocked()

    def search(
        self,
        query_embedding: np.ndarray,
        top_k: int = Config.TOP_K_RESULTS,
        allowed_scopes: Optional[set[str]] = None,
        owner_id: Optional[str] = None,
        metadata_filters: Optional[dict[str, str]] = None,
    ) -> list[tuple[dict, float]]:
        """
        Search the vector store for the top-k most similar chunks, with optional
        scope, owner_id (tenant isolation), and metadata filtering.
        """
        if self.is_empty():
            return []

        query_vec = np.ascontiguousarray(query_embedding, dtype=np.float32)
        if query_vec.ndim == 1:
            query_vec = query_vec.reshape(1, -1)

        if query_vec.shape[1] != self._dimension:
            raise VectorStoreError(
                f"Query embedding dimension ({query_vec.shape[1]}) does not match "
                f"index dimension ({self._dimension})."
            )

        def _matches(meta: dict) -> bool:
            scope = meta.get("scope", "public")
            if allowed_scopes is not None and scope not in allowed_scopes:
                return False
            if scope == "private":
                if not owner_id or meta.get("owner_id") != owner_id:
                    return False
            if metadata_filters:
                for fk, fv in metadata_filters.items():
                    if fv and str(meta.get(fk, "")).lower() != str(fv).lower():
                        return False
            return True

        if self.active_backend == "faiss":
            fetch_k = min(len(self.metadata), max(top_k * 5, top_k))
            scores, indices = self.index.search(query_vec, fetch_k)
            results: list[tuple[dict, float]] = []
            for score, idx in zip(scores[0], indices[0]):
                if idx < 0 or idx >= len(self.metadata):
                    continue
                meta = self.metadata[idx]
                if _matches(meta):
                    results.append((meta, float(score)))
                if len(results) >= top_k:
                    break
            return results

        # Pure-NumPy exact cosine similarity (since vectors are L2-normalized)
        sims = (self.vectors @ query_vec.T).ravel()
        order = np.argsort(-sims)
        results = []
        for idx in order:
            meta = self.metadata[int(idx)]
            if _matches(meta):
                results.append((meta, float(sims[int(idx)])))
            if len(results) >= top_k:
                break
        return results

    def get_ingested_documents(self, owner_id: Optional[str] = None) -> list[dict]:
        """
        Return a summary list of unique documents visible to `owner_id`.
        Private documents are NEVER returned when `owner_id` is omitted.
        """
        docs: dict[str, dict] = {}
        for item in self.metadata:
            scope = item.get("scope", "public")
            if scope == "private":
                if not owner_id or item.get("owner_id") != owner_id:
                    continue
            file_hash = item.get("file_hash", item.get("file_name", "unknown"))
            key = f"{scope}:{item.get('owner_id', '')}:{file_hash}"
            if key not in docs:
                docs[key] = {
                    "document_name": item.get("document_name", "Unknown"),
                    "file_name": item.get("file_name", "unknown.pdf"),
                    "file_hash": file_hash,
                    "source_type": item.get("source_type", "official"),
                    "scope": scope,
                    "government_department": item.get("government_department", ""),
                    "topic": item.get("topic", ""),
                    "source_url": item.get("source_url", ""),
                    "chunk_count": 0,
                }
            docs[key]["chunk_count"] += 1
        return list(docs.values())

    def delete_document(
        self,
        file_hash: str,
        owner_id: str,
        scope: str = "private",
    ) -> int:
        """
        Safely delete all vectors and metadata for a user's own private document,
        preserving all public documents and other users' private documents.
        """
        if scope != "private":
            raise PermissionError(
                "Public/org documents cannot be deleted via user-scoped deletion."
            )
        if not owner_id:
            raise PermissionError("owner_id is required to delete a private document.")

        with interprocess_lock(self.lock_path):
            self._load_unlocked()
            keep_indices = [
                idx
                for idx, item in enumerate(self.metadata)
                if not (
                    item.get("file_hash") == file_hash
                    and item.get("scope", "public") == "private"
                    and item.get("owner_id") == owner_id
                )
            ]
            removed = len(self.metadata) - len(keep_indices)
            if removed == 0:
                return 0

            self.metadata = [self.metadata[i] for i in keep_indices]
            self._ingested_hashes = {
                item["file_hash"] for item in self.metadata if item.get("file_hash")
            }

            if self.active_backend == "faiss":
                if self.index is not None:
                    dim = int(self.index.d)
                    if keep_indices:
                        kept_vecs = np.vstack([self.index.reconstruct(i) for i in keep_indices]).astype(np.float32)
                        self.index = self._faiss.IndexFlatIP(dim)
                        self.index.add(kept_vecs)
                    else:
                        self.index = self._faiss.IndexFlatIP(dim)
            else:
                if self.vectors is not None:
                    if keep_indices:
                        self.vectors = np.ascontiguousarray(self.vectors[keep_indices], dtype=np.float32)
                    else:
                        self.vectors = np.empty((0, int(self.vectors.shape[1])), dtype=np.float32)

            self._save_unlocked()
            return removed

    def reload_if_stale(self) -> bool:
        """
        Check on-disk `metadata.json` mtime_ns under lock and reload if another
        session or process updated or cleared the vector store.
        """
        with interprocess_lock(self.lock_path):
            if not self.metadata_path.exists():
                if self.metadata or self.index is not None or self.vectors is not None:
                    self.index = None
                    self.vectors = None
                    self.metadata = []
                    self._ingested_hashes = set()
                    self._loaded_mtime_ns = 0
                    return True
                return False

            disk_mtime = self.metadata_path.stat().st_mtime_ns
            if disk_mtime != self._loaded_mtime_ns:
                return self._load_unlocked()
            return False

    def reindex_with_embedder(self, new_embedder, batch_size: int = 32) -> int:
        """
        Safely re-embed all existing chunks with `new_embedder` without losing
        documents, ownership (`owner_id`, `scope`), or `doc_id` lineage.
        If `new_embedder` fails, the existing index on disk and in memory is preserved.
        """
        with interprocess_lock(self.lock_path):
            if self.metadata_path.exists():
                # Load current metadata regardless of old model name
                with open(self.metadata_path, "r", encoding="utf-8") as f:
                    current_meta = json.load(f)
            else:
                current_meta = list(self.metadata)

            if not current_meta:
                self.embedding_model = new_embedder.model_name
                return 0

            texts = [m.get("text", "") for m in current_meta]
            new_vecs = new_embedder.embed_texts(texts, batch_size=batch_size)
            new_vecs = np.ascontiguousarray(new_vecs, dtype=np.float32)
            if new_vecs.shape[0] != len(current_meta):
                raise VectorStoreError("Re-embedding returned mismatched vector count.")

            new_dim = int(new_vecs.shape[1])
            new_model_name = new_embedder.model_name

            # Stamp updated embedding_model per chunk while preserving all lineage/owner fields
            updated_meta: list[dict] = []
            for m in current_meta:
                copy_m = dict(m)
                copy_m["embedding_model"] = new_model_name
                updated_meta.append(copy_m)

            if self.active_backend == "faiss":
                new_index = self._faiss.IndexFlatIP(new_dim)
                new_index.add(new_vecs)
                self.index = new_index
            else:
                self.vectors = new_vecs

            self.metadata = updated_meta
            self.embedding_model = new_model_name
            self._ingested_hashes = {
                item["file_hash"] for item in self.metadata if item.get("file_hash")
            }
            self._save_unlocked()
            return len(updated_meta)

    def clear(self, auth_manager=None, session_token: str = "") -> None:
        """
        Globally clear the entire vector store.
        Requires a verified server-side administrator session via `auth_manager.require_admin()`.
        """
        if auth_manager is None or not session_token:
            raise PermissionError(
                "Global vector store clear requires a verified administrator session."
            )
        auth_manager.require_admin(session_token)
        self.index = None
        self.vectors = None
        self.metadata = []
        self._ingested_hashes = set()
        for path in (
            self.index_path,
            self.numpy_path,
            self.metadata_path,
            self.info_path,
        ):
            if path.exists():
                path.unlink()
