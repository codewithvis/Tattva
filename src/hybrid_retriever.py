"""
Advanced Hybrid RAG Engine for Tattva (Phase C).

Combines:
- Dense semantic vector search (FAISS / NumPy)
- Sparse BM25 keyword search (exact government form/section/acronym matching)
- Reciprocal Rank Fusion (RRF)
- Query complexity routing (fast vs. multi-query deep retrieval)
- Domain acronym expansion & query rewriting
- Metadata, jurisdiction, and tenant-scope filtering
- Lightweight overlap + semantic reranking
"""

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from config import Config
from src.embeddings import EmbeddingManager
from src.query_understanding import QueryUnderstandingEngine
from src.retriever import RetrievalResult, RetrievedChunk
from src.vector_store import FAISSVectorStore

# Common Indian government service acronyms for query expansion
INDIAN_GOV_ACRONYMS: dict[str, str] = {
    "pan": "Permanent Account Number PAN",
    "dl": "Driving Licence DL",
    "ll": "Learner Licence",
    "rc": "Registration Certificate",
    "uidai": "Aadhaar UIDAI",
    "epic": "Voter ID EPIC Election Commission",
    "psk": "Passport Seva Kendra",
    "urn": "Update Request Number",
    "itr": "Income Tax Return",
    "obc": "Other Backward Class caste certificate",
    "sc": "Scheduled Caste certificate",
    "st": "Scheduled Tribe certificate",
    "ews": "Economically Weaker Section",
}


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9\u0900-\u097f]+", (text or "").lower())


class BM25Index:
    """Lightweight pure-Python BM25Okapi index over chunk metadata."""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.corpus_tokens: list[list[str]] = []
        self.doc_freqs: Counter[str] = Counter()
        self.avg_doc_len: float = 0.0
        self.metadata_ref: list[dict] = []

    def build(self, metadata_list: list[dict]) -> None:
        self.metadata_ref = metadata_list
        self.corpus_tokens = []
        self.doc_freqs = Counter()

        total_len = 0
        for item in metadata_list:
            text = f"{item.get('document_name', '')} {item.get('topic', '')} {item.get('text', '')}"
            tokens = _tokenize(text)
            self.corpus_tokens.append(tokens)
            total_len += len(tokens)
            for tok in set(tokens):
                self.doc_freqs[tok] += 1

        n = len(self.corpus_tokens)
        self.avg_doc_len = (total_len / n) if n > 0 else 0.0

    def search(
        self,
        query: str,
        top_k: int = 10,
        allowed_scopes: Optional[set[str]] = None,
        owner_id: Optional[str] = None,
        metadata_filters: Optional[dict[str, str]] = None,
    ) -> list[tuple[int, float]]:
        """Return list of (metadata_index, bm25_score) sorted descending."""
        if not self.corpus_tokens:
            return []

        q_tokens = _tokenize(query)
        if not q_tokens:
            return []

        n_docs = len(self.corpus_tokens)
        scores: list[tuple[int, float]] = []

        for idx, doc_tokens in enumerate(self.corpus_tokens):
            meta = self.metadata_ref[idx]
            scope = meta.get("scope", "public")
            if allowed_scopes is not None and scope not in allowed_scopes:
                continue
            if scope == "private" and (not owner_id or meta.get("owner_id") != owner_id):
                continue
            if metadata_filters:
                skip = False
                for fk, fv in metadata_filters.items():
                    if fv and str(meta.get(fk, "")).lower() != str(fv).lower():
                        skip = True
                        break
                if skip:
                    continue

            tf = Counter(doc_tokens)
            doc_len = len(doc_tokens) or 1
            score = 0.0
            for qt in q_tokens:
                if qt not in tf:
                    continue
                df = self.doc_freqs.get(qt, 0)
                idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
                freq = tf[qt]
                denom = freq + self.k1 * (1.0 - self.b + self.b * (doc_len / (self.avg_doc_len or 1.0)))
                score += idf * ((freq * (self.k1 + 1.0)) / denom)

            if score > 0.0:
                scores.append((idx, score))

        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:top_k]


@dataclass
class QueryPlan:
    """Output of the query router and expander."""

    original_query: str
    complexity: str  # "simple" | "complex"
    expanded_queries: list[str] = field(default_factory=list)
    detected_jurisdiction: str = ""


class HybridRetriever:
    """
    Upgraded Hybrid RAG Retriever combining Dense + BM25 + RRF + Reranking.
    """

    def __init__(
        self,
        embedding_manager: EmbeddingManager,
        vector_store: FAISSVectorStore,
        top_k: int = Config.TOP_K_RESULTS,
        relevance_threshold: float = Config.RELEVANCE_THRESHOLD,
    ) -> None:
        self.embedding_manager = embedding_manager
        self.vector_store = vector_store
        self.top_k = top_k
        self.relevance_threshold = relevance_threshold
        self._bm25 = BM25Index()
        self._bm25_count = -1

    def _ensure_bm25(self) -> None:
        if self._bm25_count != len(self.vector_store.metadata):
            self._bm25.build(self.vector_store.metadata)
            self._bm25_count = len(self.vector_store.metadata)

    @staticmethod
    def route_and_expand(query: str) -> QueryPlan:
        """
        Classify query complexity and generate expanded sub-queries when needed.
        """
        cleaned = (query or "").strip()
        tokens = _tokenize(cleaned)

        # Expand known Indian government acronyms
        expanded_terms: list[str] = []
        for tok in tokens:
            if tok in INDIAN_GOV_ACRONYMS:
                expanded_terms.append(INDIAN_GOV_ACRONYMS[tok])

        rewritten = cleaned
        if expanded_terms:
            rewritten = f"{cleaned} ({' '.join(expanded_terms)})"

        # Detect complexity: multi-clause, comparison, or long situational query
        is_complex = (
            len(tokens) > 14
            or " and " in cleaned.lower()
            or "compare" in cleaned.lower()
            or "expire" in cleaned.lower()
            or "shifted" in cleaned.lower()
            or "moved" in cleaned.lower()
        )
        queries = [rewritten]
        if is_complex:
            # Split compound questions on 'and' / '?' for multi-query retrieval
            parts = [p.strip() for p in re.split(r"\?|\band\b", cleaned, flags=re.IGNORECASE) if len(p.strip()) > 10]
            for part in parts[:3]:
                if part not in queries:
                    queries.append(part)

        return QueryPlan(
            original_query=cleaned,
            complexity="complex" if is_complex else "simple",
            expanded_queries=queries,
        )

    def retrieve(
        self,
        query: str,
        allowed_scopes: Optional[set[str]] = None,
        owner_id: Optional[str] = None,
        metadata_filters: Optional[dict[str, str]] = None,
        top_k: Optional[int] = None,
    ) -> RetrievalResult:
        """
        Execute hybrid retrieval (Dense + BM25 + RRF + Reranking) with tenant isolation.
        """
        cleaned_query = (query or "").strip()
        if not cleaned_query:
            return RetrievalResult(
                query="",
                has_relevant_results=False,
                status_message="Please enter a non-empty question.",
            )

        if self.vector_store.is_empty():
            return RetrievalResult(
                query=cleaned_query,
                has_relevant_results=False,
                store_empty=True,
                status_message=(
                    "The knowledge base is currently empty. Please ingest official "
                    "government PDFs or upload a PDF document first."
                ),
            )

        self._ensure_bm25()
        parsed_q = QueryUnderstandingEngine.parse(cleaned_query)
        plan = self.route_and_expand(parsed_q.normalized_query)
        target_k = top_k or (self.top_k + 2 if plan.complexity == "complex" else self.top_k)
        fetch_k = max(target_k * 3, 10)

        candidates: dict[str, dict] = {}
        model_ver = self.embedding_manager.model_name

        for q_text in plan.expanded_queries:
            q_vec = self.embedding_manager.embed_query(q_text)
            dense_hits = self.vector_store.search(
                q_vec,
                top_k=fetch_k,
                allowed_scopes=allowed_scopes,
                owner_id=owner_id,
                metadata_filters=metadata_filters,
            )
            for rank, (meta, d_score) in enumerate(dense_hits, start=1):
                cid = meta.get("chunk_id", "")
                entry = candidates.setdefault(
                    cid, {"meta": meta, "dense_score": 0.0, "rrf": 0.0, "bm25_score": 0.0}
                )
                entry["dense_score"] = max(entry["dense_score"], float(d_score))
                entry["rrf"] += 1.0 / (60.0 + rank)

            bm25_hits = self._bm25.search(
                q_text,
                top_k=fetch_k,
                allowed_scopes=allowed_scopes,
                owner_id=owner_id,
                metadata_filters=metadata_filters,
            )
            for rank, (meta_idx, b_score) in enumerate(bm25_hits, start=1):
                meta = self.vector_store.metadata[meta_idx]
                cid = meta.get("chunk_id", str(meta_idx))
                entry = candidates.setdefault(
                    cid, {"meta": meta, "dense_score": 0.0, "rrf": 0.0, "bm25_score": 0.0}
                )
                entry["bm25_score"] = max(entry["bm25_score"], float(b_score))
                entry["rrf"] += 1.0 / (60.0 + rank)

        q_token_set = set(_tokenize(plan.expanded_queries[0]))
        reranked: list[RetrievedChunk] = []

        for cid, entry in candidates.items():
            meta = entry["meta"]
            doc_tokens = set(_tokenize(meta.get("text", "")))
            overlap = len(q_token_set & doc_tokens) / max(len(q_token_set), 1)
            combined_score = (
                0.60 * entry["dense_score"]
                + 0.25 * min(overlap * 1.5, 1.0)
                + 0.15 * min(entry["rrf"] * 15.0, 1.0)
            )

            if entry["dense_score"] < (self.relevance_threshold * 0.75) and combined_score < self.relevance_threshold:
                continue

            if entry["dense_score"] > 0 and entry["bm25_score"] > 0:
                ret_method = "hybrid_rrf"
            elif entry["bm25_score"] > 0:
                ret_method = "bm25"
            else:
                ret_method = "dense"

            reranked.append(
                RetrievedChunk(
                    chunk_id=cid or meta.get("chunk_id", ""),
                    text=meta.get("text", ""),
                    document_name=meta.get("document_name", "Unknown Document"),
                    page_number=int(meta.get("page_number", 0)),
                    score=round(combined_score, 4),
                    source_type=meta.get("source_type", "official"),
                    source_url=meta.get("source_url", ""),
                    government_department=meta.get("government_department", ""),
                    topic=meta.get("topic", ""),
                    file_name=meta.get("file_name", ""),
                    doc_id=meta.get("doc_id", ""),
                    retrieval_method=ret_method,
                    model_version=meta.get("embedding_model", model_ver),
                    dense_score=round(entry["dense_score"], 4),
                    bm25_score=round(entry["bm25_score"], 4),
                )
            )

        reranked.sort(key=lambda c: c.score, reverse=True)

        # Near-duplicate suppression: never collapse chunks that differ in material facts
        # (fees, forms, years, jurisdictions, or applicant categories)
        def _material_signature(ch: RetrievedChunk) -> tuple:
            low = ch.text.lower()
            forms = tuple(sorted(set(re.findall(r"\bform\s+[0-9]+[a-z]*\b", low))))
            fees = tuple(sorted(set(re.findall(r"(?:rs\.?|inr|₹)\s*[0-9,]+", low))))
            years = tuple(sorted(set(re.findall(r"\b20[1-3][0-9]\b", low))))
            cats = tuple(w for w in ("nri", "resident", "minor", "tatkaal", "normal") if w in low)
            return (forms, fees, years, cats)

        final_chunks: list[RetrievedChunk] = []
        seen_entries: list[tuple[set[str], tuple]] = []
        for ch in reranked:
            ch_toks = set(_tokenize(ch.text))
            ch_sig = _material_signature(ch)
            is_dup = False
            for prev_toks, prev_sig in seen_entries:
                union_len = len(ch_toks | prev_toks)
                if union_len > 0 and (len(ch_toks & prev_toks) / union_len) >= 0.85 and ch_sig == prev_sig:
                    is_dup = True
                    break
            if not is_dup:
                final_chunks.append(ch)
                seen_entries.append((ch_toks, ch_sig))
            if len(final_chunks) >= target_k:
                break

        if not final_chunks:
            return RetrievalResult(
                query=cleaned_query,
                chunks=[],
                has_relevant_results=False,
                store_empty=False,
                status_message=(
                    "No sufficiently relevant passages were found in the available "
                    "documents to answer this question."
                ),
            )

        return RetrievalResult(
            query=cleaned_query,
            chunks=final_chunks,
            has_relevant_results=True,
            store_empty=False,
            status_message=(
                f"Hybrid retrieval ({plan.complexity}) found {len(final_chunks)} relevant passage(s)."
            ),
        )
