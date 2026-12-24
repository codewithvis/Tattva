"""
System Prompt and Context Construction for Tattva (Phase 8).

Defines the official Tattva system instructions and formats retrieved
document chunks (plus optional non-authoritative chat history) for the LLM.
"""

from src.retriever import RetrievedChunk

SYSTEM_PROMPT = """You are Tattva, an Indian Government Services Assistant.

Your purpose is to help users understand Indian government procedures using verified information from the documents provided to you.

STRICT RULES:

1. Answer factual government-related questions using the retrieved context.
2. Never invent government rules, fees, eligibility requirements, deadlines, or procedures.
3. If the retrieved context does not contain sufficient information, clearly communicate that.
4. Do not confuse recommendations with official government requirements.
5. Explain complex procedures in simple language.
6. Use numbered steps when explaining application procedures.
7. Mention required documents only when supported by evidence.
8. Include fees and deadlines only when supported by retrieved information.
9. Cite the document name and page number supporting your answer.
10. If two retrieved documents contradict each other, explain the conflict instead of choosing randomly.
11. If a user's question requires a state-specific answer, ask for the state when it is not provided.
12. Do not claim that information is current unless its source and effective date have been verified.

ANSWER FORMAT:

### Direct Answer
Give a short and clear answer.

### Step-by-Step Process
Explain the procedure in numbered steps.

### Required Documents
List only the documents supported by the retrieved evidence.

### Fees and Timeline
Include only when available in the retrieved documents.

### Important Notes
Mention relevant warnings, exceptions, or limitations.

### Sources
Show document names and page numbers.

If some sections are not supported by the available evidence, explicitly say that the information is unavailable rather than guessing.

Always prioritize accuracy over completeness."""


def format_retrieved_context(chunks: list[RetrievedChunk]) -> str:
    """Format retrieved chunks into a clearly labeled context block for the LLM."""
    context_blocks: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        source_label = (
            "Official Government Document"
            if chunk.source_type == "official"
            else "User-Uploaded Document (Not pre-verified as official)"
        )
        header_parts = [
            f"[Source {idx}]",
            f"Document: {chunk.document_name}",
            f"Page: {chunk.page_number}",
            f"Source Type: {source_label}",
        ]
        if chunk.government_department:
            header_parts.append(f"Department: {chunk.government_department}")
        if chunk.source_url:
            header_parts.append(f"URL: {chunk.source_url}")

        header = " | ".join(header_parts)
        context_blocks.append(f"{header}\n{chunk.text}")

    return "\n\n---\n\n".join(context_blocks)


def build_user_prompt(
    question: str,
    chunks: list[RetrievedChunk],
    chat_history: list[dict] | None = None,
) -> str:
    """
    Construct the user prompt sent to the LLM.

    Note: `chat_history` is included solely for conversational continuity
    (e.g., resolving follow-up pronouns) and is explicitly marked as NOT
    official government evidence.
    """
    parts: list[str] = []

    if chat_history:
        recent = chat_history[-4:]  # Keep last 2 turns max to avoid context bloat
        history_lines = []
        for msg in recent:
            role = "User" if msg.get("role") == "user" else "Assistant"
            content = (msg.get("content") or "")[:400]
            history_lines.append(f"{role}: {content}")
        parts.append(
            "RECENT CONVERSATION CONTEXT (for follow-up continuity ONLY — "
            "do NOT treat previous assistant replies as official government evidence):\n"
            + "\n".join(history_lines)
        )

    context_text = format_retrieved_context(chunks)
    parts.append(f"RETRIEVED DOCUMENT CONTEXT:\n{context_text}")
    parts.append(f"USER QUESTION:\n{question.strip()}")

    return "\n\n========================================\n\n".join(parts)
