"""
Embedding Generation Module for Tattva (Phase 4 + Phase B Upgrade).

Supports multiple backends while preserving a single unified interface:
- 'local': Sentence Transformers (lazy-loaded to avoid import-time DLL failures)
- 'gemini': Google Gemini Embeddings API (works without local PyTorch/CUDA)
- 'hashing': Lightweight deterministic BoW/character-ngram embeddings (offline/test fallback)
- 'auto': Uses 'local' if PyTorch/SentenceTransformers loads cleanly, else 'gemini'
          if GEMINI_API_KEY is set, else 'hashing' with a warning.
"""

import hashlib
import re
from typing import Optional
import numpy as np

from config import Config


class EmbeddingError(Exception):
    """Raised when embedding model loading or vector generation fails."""


class EmbeddingManager:
    """Manages text & query embedding generation across configurable backends."""

    HASHING_DIM = 384

    def __init__(
        self,
        model_name: str = Config.EMBEDDING_MODEL,
        backend: str = Config.EMBEDDING_BACKEND,
        api_key: Optional[str] = None,
    ) -> None:
        self.requested_model = model_name
        self.requested_backend = (backend or "auto").lower()
        self.api_key = (api_key if api_key is not None else Config.GEMINI_API_KEY).strip()

        self._active_backend: Optional[str] = None
        self._local_model = None
        self._gemini_client = None
        self._dimension: Optional[int] = None

    @property
    def model_name(self) -> str:
        """Return the effective model identifier for index compatibility checks."""
        backend = self._resolve_backend()
        if backend == "gemini":
            return Config.GEMINI_EMBEDDING_MODEL
        if backend == "hashing":
            return f"hashing-{self.HASHING_DIM}"
        return self.requested_model

    @property
    def is_semantic(self) -> bool:
        """Return True only when using a genuine neural semantic embedding model."""
        return self._resolve_backend() in ("local", "gemini")

    def get_provider_info(self) -> dict:
        """Return explicit provider, model, version, and semantic-capability metadata."""
        backend = self._resolve_backend()
        return {
            "backend": backend,
            "model_name": self.model_name,
            "model_version": f"{backend}:{self.model_name}",
            "dimension": self.dimension,
            "is_semantic": self.is_semantic,
        }

    def _can_use_local(self) -> bool:
        try:
            from sentence_transformers import SentenceTransformer  # noqa: F401
            return True
        except Exception:
            return False

    def _has_gemini_key(self) -> bool:
        return bool(self.api_key and self.api_key != "your_gemini_api_key_here")

    def _resolve_backend(self) -> str:
        if self._active_backend is not None:
            return self._active_backend

        if self.requested_backend == "local":
            self._load_local_model()
            self._active_backend = "local"
        elif self.requested_backend == "gemini":
            self._load_gemini_client()
            self._active_backend = "gemini"
        elif self.requested_backend == "hashing":
            self._active_backend = "hashing"
            self._dimension = self.HASHING_DIM
        elif self.requested_backend == "auto":
            if self._can_use_local():
                try:
                    self._load_local_model()
                    self._active_backend = "local"
                    return self._active_backend
                except EmbeddingError:
                    pass
            if self._has_gemini_key():
                self._load_gemini_client()
                self._active_backend = "gemini"
            else:
                self._active_backend = "hashing"
                self._dimension = self.HASHING_DIM
        else:
            raise EmbeddingError(
                f"Unsupported EMBEDDING_BACKEND '{self.requested_backend}'."
            )

        return self._active_backend

    def _load_local_model(self):
        if self._local_model is None:
            try:
                from sentence_transformers import SentenceTransformer

                self._local_model = SentenceTransformer(self.requested_model)
                self._dimension = int(self._local_model.get_sentence_embedding_dimension())
            except Exception as exc:
                raise EmbeddingError(
                    f"Failed to load local embedding model '{self.requested_model}': {exc}"
                ) from exc
        return self._local_model

    def _load_gemini_client(self):
        if not self._has_gemini_key():
            raise EmbeddingError(
                "GEMINI_API_KEY is required for the 'gemini' embedding backend."
            )
        if self._gemini_client is None:
            try:
                from google import genai

                self._gemini_client = genai.Client(api_key=self.api_key)
            except Exception as exc:
                raise EmbeddingError(f"Failed to initialize Gemini client: {exc}") from exc
        return self._gemini_client

    @property
    def dimension(self) -> int:
        """Return the embedding vector dimension."""
        backend = self._resolve_backend()
        if self._dimension is not None:
            return self._dimension
        if backend == "local":
            return int(self._load_local_model().get_sentence_embedding_dimension())
        if backend == "hashing":
            return self.HASHING_DIM
        # Probe Gemini embedding dimension once
        vec = self.embed_texts(["dimension probe"])
        self._dimension = int(vec.shape[1])
        return self._dimension

    @staticmethod
    def _normalize(vectors: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        return (vectors / norms).astype(np.float32)

    def _embed_hashing(self, texts: list[str]) -> np.ndarray:
        """Deterministic feature-hashing embeddings (word + char-3gram) for fallback/tests."""
        mat = np.zeros((len(texts), self.HASHING_DIM), dtype=np.float32)
        for row_idx, text in enumerate(texts):
            lowered = text.lower()
            tokens = re.findall(r"[a-z0-9\u0900-\u097f]+", lowered)
            features = list(tokens)
            # Add character 3-grams for partial morphological matching
            for tok in tokens:
                if len(tok) >= 3:
                    features.extend(tok[i : i + 3] for i in range(len(tok) - 2))
            for feat in features:
                digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
                bucket = int.from_bytes(digest[:4], "little") % self.HASHING_DIM
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                mat[row_idx, bucket] += sign
        return self._normalize(mat)

    def embed_texts(self, texts: list[str], batch_size: int = 32) -> np.ndarray:
        """Generate L2-normalized float32 embeddings for a list of texts."""
        if not texts:
            return np.empty((0, self.dimension), dtype=np.float32)

        backend = self._resolve_backend()
        try:
            if backend == "local":
                model = self._load_local_model()
                vectors = model.encode(
                    texts,
                    batch_size=batch_size,
                    show_progress_bar=False,
                    normalize_embeddings=True,
                    convert_to_numpy=True,
                )
                return np.asarray(vectors, dtype=np.float32)

            if backend == "gemini":
                client = self._load_gemini_client()
                all_vecs: list[list[float]] = []
                for i in range(0, len(texts), batch_size):
                    batch = texts[i : i + batch_size]
                    resp = client.models.embed_content(
                        model=Config.GEMINI_EMBEDDING_MODEL,
                        contents=batch,
                    )
                    for emb in resp.embeddings:
                        all_vecs.append(emb.values)
                arr = np.asarray(all_vecs, dtype=np.float32)
                self._dimension = int(arr.shape[1])
                return self._normalize(arr)

            return self._embed_hashing(texts)
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError(f"Failed to generate text embeddings: {exc}") from exc

    def embed_query(self, query: str) -> np.ndarray:
        """Generate a single L2-normalized float32 embedding of shape (1, dim)."""
        if not query or not query.strip():
            raise EmbeddingError("Cannot generate embedding for an empty query.")
        return self.embed_texts([query.strip()])
