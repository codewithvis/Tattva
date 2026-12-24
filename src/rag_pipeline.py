"""
End-to-End RAG Pipeline for Tattva (Phase 8).

Connects retrieval, context construction, LLM answer generation, and
citation building while enforcing strict grounding rules.
"""

from dataclasses import dataclass, field
from typing import Optional

from src.citations import Citation, build_citations
from src.llm import BaseLLMProvider, LLMError, get_llm_provider
from src.prompt_template import SYSTEM_PROMPT, build_user_prompt
from src.retriever import RetrievalResult, RetrievedChunk, Retriever


@dataclass
class RAGResponse:
    """Complete output of the RAG pipeline for a single user question."""

    question: str
    answer: str
    citations: list[Citation] = field(default_factory=list)
    retrieved_chunks: list[RetrievedChunk] = field(default_factory=list)
    is_grounded: bool = False
    error_message: str = ""


UNSUPPORTED_ANSWER_TEMPLATE = """### Direct Answer
I cannot verify the answer to this question from the documents currently available in my knowledge base.

### Important Notes
- {reason}
- Tattva only answers factual government-service questions using verified passages retrieved from its indexed documents.
- You can upload an official PDF document in the sidebar or add official PDFs to `data/government_docs/` and run ingestion.

### Sources
No supporting sources were found in the current knowledge base."""


class RAGPipeline:
    """Orchestrates retrieval-augmented generation for Tattva."""

    def __init__(
        self,
        retriever: Retriever,
        llm_provider: Optional[BaseLLMProvider] = None,
    ) -> None:
        self.retriever = retriever
        self._llm_provider = llm_provider

    def _get_llm(self) -> BaseLLMProvider:
        if self._llm_provider is None:
            self._llm_provider = get_llm_provider()
        return self._llm_provider

    def answer_question(
        self,
        question: str,
        chat_history: Optional[list[dict]] = None,
    ) -> RAGResponse:
        """
        Process a user question through the full RAG pipeline:
        1. Retrieve relevant chunks from FAISS.
        2. If none meet the relevance threshold, return an honest unsupported response.
        3. Construct prompt with retrieved context + system instructions.
        4. Generate answer via LLM.
        5. Attach verifiable citations from the retrieved chunks.
        """
        cleaned_question = (question or "").strip()
        if not cleaned_question:
            return RAGResponse(
                question="",
                answer="Please enter a question about an Indian government service.",
                is_grounded=False,
            )

        retrieval: RetrievalResult = self.retriever.retrieve(cleaned_question)

        if not retrieval.has_relevant_results:
            return RAGResponse(
                question=cleaned_question,
                answer=UNSUPPORTED_ANSWER_TEMPLATE.format(
                    reason=retrieval.status_message
                ),
                citations=[],
                retrieved_chunks=[],
                is_grounded=False,
            )

        user_prompt = build_user_prompt(
            question=cleaned_question,
            chunks=retrieval.chunks,
            chat_history=chat_history,
        )

        try:
            llm = self._get_llm()
            answer_text = llm.generate(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
        except LLMError as exc:
            return RAGResponse(
                question=cleaned_question,
                answer=(
                    "### Error Generating Answer\n"
                    f"{exc}\n\n"
                    "However, relevant passages were retrieved from the knowledge base "
                    "and are shown in the sources below."
                ),
                citations=build_citations(retrieval.chunks),
                retrieved_chunks=retrieval.chunks,
                is_grounded=False,
                error_message=str(exc),
            )

        citations = build_citations(retrieval.chunks)
        return RAGResponse(
            question=cleaned_question,
            answer=answer_text,
            citations=citations,
            retrieved_chunks=retrieval.chunks,
            is_grounded=True,
        )
