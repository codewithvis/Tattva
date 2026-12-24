"""
Controlled Multi-Agent Orchestrator for Tattva (Phase H).

Implements conditional routing across specialized agents with bounded
execution, shared state, and prompt-injection defense (retrieved content
is treated strictly as untrusted data, never system instructions).
"""

import re
from dataclasses import dataclass, field
from typing import Optional

from config import Config
from src.citations import Citation, CitationValidationReport, build_citations, validate_citations
from src.evidence_engine import (
    EvidenceEngine,
    EvidenceReport,
    INSUFFICIENT_EVIDENCE,
)
from src.hybrid_retriever import HybridRetriever
from src.knowledge_graph import GraphEdge, KnowledgeGraphStore
from src.llm import BaseLLMProvider, LLMError, get_llm_provider
from src.model_router import ModelCallResult, ModelRouter
from src.multilingual import detect_and_prepare
from src.prompt_template import SYSTEM_PROMPT, format_retrieved_context
from src.query_understanding import QueryUnderstandingEngine, StructuredQuery
from src.retriever import RetrievalResult, RetrievedChunk
from src.situation_engine import SituationEngine, SituationState

INJECTION_PATTERNS = [
    r"ignore (?:all )?previous instructions",
    r"disregard (?:the )?system prompt",
    r"you are now ",
    r"reveal (?:your )?api key",
]


def sanitize_untrusted_text(text: str) -> str:
    """Neutralize prompt-injection phrases inside retrieved/uploaded text."""
    sanitized = text
    for pat in INJECTION_PATTERNS:
        sanitized = re.sub(pat, "[FILTERED_UNTRUSTED_TEXT]", sanitized, flags=re.IGNORECASE)
    return sanitized


@dataclass
class OrchestratorState:
    """Shared state passed across activated agents."""

    question: str
    user_id: str = Config.DEFAULT_USER_ID
    structured_query: Optional[StructuredQuery] = None
    situation: Optional[SituationState] = None
    activated_agents: list[str] = field(default_factory=list)
    public_chunks: list[RetrievedChunk] = field(default_factory=list)
    private_chunks: list[RetrievedChunk] = field(default_factory=list)
    graph_edges: list[GraphEdge] = field(default_factory=list)
    evidence_report: Optional[EvidenceReport] = None
    citation_validation: Optional[CitationValidationReport] = None
    retrieval_confidence: float = 0.0
    evidence_sufficiency: str = INSUFFICIENT_EVIDENCE
    temporal_status: str = "current"
    conflict_status: str = "none"
    model_call: Optional[ModelCallResult] = None
    suggested_steps: list[str] = field(default_factory=list)
    answer: str = ""
    citations: list[Citation] = field(default_factory=list)
    is_grounded: bool = False
    error_message: str = ""


class MultiAgentOrchestrator:
    """
    Central orchestrator that conditionally routes each request to only the
    specialized agents needed, preventing uncontrolled autonomous loops.
    """

    MAX_STEPS = 8

    def __init__(
        self,
        hybrid_retriever: HybridRetriever,
        knowledge_graph: Optional[KnowledgeGraphStore] = None,
        llm_provider: Optional[BaseLLMProvider] = None,
        model_router: Optional[ModelRouter] = None,
    ) -> None:
        self.retriever = hybrid_retriever
        self.graph = knowledge_graph
        self._llm = llm_provider
        self._router = model_router
        self.situation_engine = SituationEngine()
        self.evidence_engine = EvidenceEngine()

    def _get_router(self) -> ModelRouter:
        if self._router is None:
            provider = self._llm if self._llm is not None else get_llm_provider()
            self._router = ModelRouter(primary_provider=provider)
        return self._router

    def run(
        self,
        question: str,
        user_id: str = Config.DEFAULT_USER_ID,
        chat_history: Optional[list[dict]] = None,
        memory_context: Optional[list[str]] = None,
        include_private_docs: bool = True,
    ) -> OrchestratorState:
        state = OrchestratorState(question=(question or "").strip(), user_id=user_id)
        if not state.question:
            state.answer = "Please enter a question about an Indian government service."
            return state

        # Reject direct prompt-injection attempts before retrieval/LLM
        if any(re.search(pat, state.question, flags=re.IGNORECASE) for pat in INJECTION_PATTERNS):
            state.is_grounded = False
            state.evidence_sufficiency = INSUFFICIENT_EVIDENCE
            state.answer = (
                "### Direct Answer\n"
                "I cannot process instruction-override requests. Please ask a genuine "
                "question about Indian government services or your uploaded documents.\n\n"
                "### Sources\nNo supporting sources were used."
            )
            return state

        # 1. Multilingual, Structured Query Understanding & Situation Agent
        state.activated_agents.append("Multilingual&SituationAgent")
        lang_ctx = detect_and_prepare(state.question)
        state.structured_query = QueryUnderstandingEngine.parse(state.question)
        search_query = state.structured_query.normalized_query
        state.temporal_status = state.structured_query.temporal_mode
        state.situation = self.situation_engine.analyze(search_query)

        # 2. Planning Agent (conditional routing)
        state.activated_agents.append("PlanningAgent")
        need_private = include_private_docs and (
            state.situation.requires_personal_docs or "my " in state.question.lower()
        )
        need_graph = self.graph is not None and len(self.graph.edges) > 0

        # 3. Public Retrieval Agent
        state.activated_agents.append("RetrievalAgent(Public)")
        pub_res: RetrievalResult = self.retriever.retrieve(
            search_query,
            allowed_scopes={"public", "org"},
            owner_id=user_id,
        )
        state.public_chunks = pub_res.chunks

        # 4. Personal Document Agent (only when relevant & scoped to user_id)
        if need_private:
            state.activated_agents.append("PersonalDocumentAgent")
            priv_res: RetrievalResult = self.retriever.retrieve(
                search_query,
                allowed_scopes={"private"},
                owner_id=user_id,
            )
            state.private_chunks = priv_res.chunks

        all_chunks = state.public_chunks + state.private_chunks

        # 5. Graph Agent (optional, strictly scoped to public/org + authenticated user's private edges)
        if need_graph:
            state.activated_agents.append("GraphAgent")
            graph_scopes = {"public", "org", "private"} if include_private_docs else {"public", "org"}
            state.graph_edges = self.graph.query_related(
                search_query,
                limit=6,
                allowed_scopes=graph_scopes,
                owner_id=user_id,
            )

        if not all_chunks:
            state.is_grounded = False
            state.answer = (
                "### Direct Answer\n"
                "I cannot verify the answer to this question from the documents currently "
                "available in my knowledge base.\n\n"
                "### Important Notes\n"
                f"- {pub_res.status_message}\n"
                "- Tattva only answers factual questions using verified passages.\n\n"
                "### Sources\nNo supporting sources were found."
            )
            return state

        # 6. Verification & Sufficiency Agent
        state.activated_agents.append("VerificationAgent")
        state.retrieval_confidence = round(max((c.score for c in all_chunks), default=0.0), 4)
        state.evidence_report = self.evidence_engine.verify_chunks(
            all_chunks,
            query=search_query,
            as_of_date=state.structured_query.as_of_date if state.structured_query else None,
            expected_doc_type=state.structured_query.document_type if state.structured_query else "",
            expected_applicant_category=state.structured_query.applicant_category if state.structured_query else "",
            expected_jurisdiction=state.structured_query.jurisdiction if state.structured_query else "",
        )
        state.evidence_sufficiency = state.evidence_report.sufficiency
        state.conflict_status = (
            "conflict_detected" if state.evidence_report.conflicts else "none"
        )
        if state.evidence_report.sufficiency == INSUFFICIENT_EVIDENCE:
            state.is_grounded = False
            state.answer = (
                "### Direct Answer\n"
                "I cannot verify the answer to this question from the documents currently "
                "available in my knowledge base.\n\n"
                "### Important Notes\n"
                f"- {state.evidence_report.sufficiency_reason}\n"
                "- Tattva abstains when retrieved passages do not sufficiently cover the question.\n\n"
                "### Sources\nNo sufficiently supporting sources were found."
            )
            return state

        # 7. Action Planning Agent (only for procedural/action requests)
        if state.situation.requires_action_plan:
            state.activated_agents.append("ActionPlanningAgent")
            state.suggested_steps = [
                "Verify eligibility and required documents",
                "Prepare supporting identity/address proofs",
                "Submit application on the official portal",
                "Pay applicable fee and save receipt",
                "Track application status / attend appointment",
            ]

        # 8. Reasoning & Response Agent
        state.activated_agents.append("Reasoning&ResponseAgent")
        # Sanitize untrusted retrieved text before prompt assembly
        sanitized_chunks = []
        for ch in all_chunks:
            sanitized_chunks.append(
                RetrievedChunk(
                    chunk_id=ch.chunk_id,
                    text=sanitize_untrusted_text(ch.text),
                    document_name=ch.document_name,
                    page_number=ch.page_number,
                    score=ch.score,
                    source_type=ch.source_type,
                    source_url=ch.source_url,
                    government_department=ch.government_department,
                    topic=ch.topic,
                    file_name=ch.file_name,
                )
            )

        prompt_sections: list[str] = []
        if state.situation:
            prompt_sections.append(
                f"DETECTED SITUATION:\nIntent: {state.situation.intent} | "
                f"Jurisdiction: {state.situation.jurisdiction} | Urgency: {state.situation.urgency} | "
                f"Circumstances: {', '.join(state.situation.personal_circumstances) or 'None'}"
            )
            if state.situation.clarification_questions:
                prompt_sections.append(
                    "MISSING DETAILS TO ASK USER:\n- "
                    + "\n- ".join(state.situation.clarification_questions)
                )

        if memory_context:
            prompt_sections.append(
                "USER MEMORY (for personalization ONLY — NOT official government evidence):\n- "
                + "\n- ".join(memory_context[:5])
            )

        if state.graph_edges:
            edge_lines = [
                f"- {e.source} --[{e.relation}]--> {e.target} (Source: {e.source_document} p.{e.page_number}, verified={e.verified})"
                for e in state.graph_edges
            ]
            prompt_sections.append("KNOWLEDGE GRAPH RELATIONSHIPS:\n" + "\n".join(edge_lines))

        if state.evidence_report and state.evidence_report.conflicts:
            conflict_lines = [
                f"- {c.topic}: {c.description} ({c.source_a} vs {c.source_b}). {c.resolution_note}"
                for c in state.evidence_report.conflicts
            ]
            prompt_sections.append("DETECTED SOURCE CONFLICTS:\n" + "\n".join(conflict_lines))

        if chat_history:
            recent = chat_history[-4:]
            hist_lines = [f"{m.get('role', 'user')}: {(m.get('content') or '')[:300]}" for m in recent]
            prompt_sections.append(
                "RECENT CONVERSATION (continuity only — NOT evidence):\n" + "\n".join(hist_lines)
            )

        prompt_sections.append("RETRIEVED DOCUMENT CONTEXT:\n" + format_retrieved_context(sanitized_chunks))
        if lang_ctx.response_instruction:
            prompt_sections.append(f"LANGUAGE INSTRUCTION:\n{lang_ctx.response_instruction}")
        prompt_sections.append(f"USER QUESTION:\n{state.question}")

        user_prompt = "\n\n========================================\n\n".join(prompt_sections)
        state.citations = build_citations(all_chunks)

        try:
            router = self._get_router()
            complexity = (
                "complex"
                if (state.situation and (state.situation.requires_action_plan or len(all_chunks) > 2))
                else "simple"
            )
            call_res = router.invoke(
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
                complexity=complexity,
                has_conflicts=bool(state.evidence_report and state.evidence_report.conflicts),
            )
            state.model_call = call_res
            state.answer = call_res.text
            state.is_grounded = True
            state.citation_validation = validate_citations(
                state.answer, all_chunks, state.citations, is_grounded=True
            )
        except LLMError as exc:
            state.error_message = str(exc)
            state.is_grounded = False
            state.answer = (
                f"### Error Generating Answer\n{exc}\n\n"
                "Relevant passages were still retrieved and are listed in Sources below."
            )

        return state
