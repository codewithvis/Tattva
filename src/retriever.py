"""
Semantic Retrieval System for Tattva (Phase 6).

Converts a user question into an embedding, searches the FAISS vector store,
filters out low-relevance chunks using a configurable similarity threshold,
and returns retrieved chunks with full source metadata.
"""

from dataclasses import dataclass, field

from config import Config
from src.embeddings import EmbeddingManager
from src.vector_store import FAISSVectorStore


@dataclass
class RetrievedChunk:
    """A single retrieved document chunk with its similarity score and metadata."""

    chunk_id: str
    text: str
    document_name: str
    page_number: int
    score: float
    source_type: str = "official"
    source_url: str = ""
    government_department: str = ""
    topic: str = ""
    file_name: str = ""
    doc_id: str = ""
    retrieval_method: str = "dense"
    model_version: str = ""
    dense_score: float = 0.0
    bm25_score: float = 0.0


@dataclass
class RetrievalResult:
    """Result of a semantic retrieval query."""

    query: str
    chunks: list[RetrievedChunk] = field(default_factory=list)
    has_relevant_results: bool = False
    store_empty: bool = False
    status_message: str = ""


class Retriever:
    """Retrieves relevant document chunks from FAISS for a given user query."""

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

    def retrieve(self, query: str) -> RetrievalResult:
        """
        Retrieve the top-k relevant document chunks for `query`.

        Filters out chunks below `self.relevance_threshold` so irrelevant
        results are not passed to the LLM.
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

        query_embedding = self.embedding_manager.embed_query(cleaned_query)
        raw_results = self.vector_store.search(query_embedding, top_k=self.top_k)

        relevant_chunks: list[RetrievedChunk] = []
        for meta, score in raw_results:
            if score < self.relevance_threshold:
                continue
            relevant_chunks.append(
                RetrievedChunk(
                    chunk_id=meta.get("chunk_id", ""),
                    text=meta.get("text", ""),
                    document_name=meta.get("document_name", "Unknown Document"),
                    page_number=int(meta.get("page_number", 0)),
                    score=score,
                    source_type=meta.get("source_type", "official"),
                    source_url=meta.get("source_url", ""),
                    government_department=meta.get("government_department", ""),
                    topic=meta.get("topic", ""),
                    file_name=meta.get("file_name", ""),
                )
            )

        if not relevant_chunks:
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
            chunks=relevant_chunks,
            has_relevant_results=True,
            store_empty=False,
            status_message=f"Retrieved {len(relevant_chunks)} relevant passage(s).",
        )
