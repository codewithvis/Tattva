"""
Continuous Evaluation Framework for Tattva (Phase M + Deduplication Fix).

Computes real Information Retrieval metrics (Recall@K, Precision@K, MRR, NDCG@K)
at the document level, ensuring Recall@K and NDCG@K are strictly bounded in [0.0, 1.0].
"""

import math
from dataclasses import dataclass


@dataclass
class RetrievalEvalResult:
    recall_at_k: float
    precision_at_k: float
    mrr: float
    ndcg_at_k: float


def evaluate_retrieval_case(
    retrieved_doc_names: list[str],
    relevant_doc_names: set[str],
    k: int = 4,
) -> RetrievalEvalResult:
    """
    Compute Recall@K, Precision@K, MRR, and NDCG@K for a single query.
    Deduplicates retrieved document names while preserving rank order for
    document-level Recall@K and NDCG@K.
    """
    top_k_chunks = retrieved_doc_names[:k]
    if not relevant_doc_names or not top_k_chunks:
        return RetrievalEvalResult(0.0, 0.0, 0.0, 0.0)

    # Chunk-level precision (fraction of top-k chunks from relevant docs)
    chunk_hits = [1 if doc in relevant_doc_names else 0 for doc in top_k_chunks]
    precision = sum(chunk_hits) / len(top_k_chunks)

    # Document-level deduplication preserving first-seen rank
    seen_docs: set[str] = set()
    unique_docs: list[str] = []
    for doc in top_k_chunks:
        if doc not in seen_docs:
            seen_docs.add(doc)
            unique_docs.append(doc)

    doc_hits = [1 if doc in relevant_doc_names else 0 for doc in unique_docs]
    recall = sum(doc_hits) / len(relevant_doc_names)

    mrr = 0.0
    for rank, h in enumerate(chunk_hits, start=1):
        if h == 1:
            mrr = 1.0 / rank
            break

    dcg = sum(h / math.log2(rank + 1) for rank, h in enumerate(doc_hits, start=1))
    ideal_hits = min(len(relevant_doc_names), len(unique_docs))
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    ndcg = (dcg / idcg) if idcg > 0 else 0.0

    return RetrievalEvalResult(
        recall_at_k=round(min(recall, 1.0), 4),
        precision_at_k=round(precision, 4),
        mrr=round(mrr, 4),
        ndcg_at_k=round(min(ndcg, 1.0), 4),
    )
