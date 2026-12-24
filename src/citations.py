"""
Citation System & Claim-Level Citation Validator for Tattva (Phase 9 + Phase 2.1).

Builds structured, verifiable citations directly from retrieved chunks and
evaluates citation reference accuracy, completeness, claim-to-evidence support,
unsupported-claim rate, and abstention correctness.
"""

from dataclasses import dataclass, field, asdict
import re
from src.retriever import RetrievedChunk


@dataclass
class Citation:
    """A verified source citation tied to a retrieved document chunk."""

    document_name: str
    page_number: int
    source_type: str
    source_url: str
    government_department: str
    relevance_score: float
    supporting_text: str
    doc_id: str = ""

    def format_label(self, index: int | None = None) -> str:
        """Format a human-readable citation string, e.g. '1. PAN Card Guide – Page 2'."""
        prefix = f"{index}. " if index is not None else ""
        tag = "Official" if self.source_type == "official" else "User Uploaded"
        return f"{prefix}{self.document_name} – Page {self.page_number} ({tag})"

    def to_dict(self) -> dict:
        """Convert citation to a JSON-serializable dictionary."""
        return asdict(self)


def build_citations(chunks: list[RetrievedChunk]) -> list[Citation]:
    """
    Create deduplicated citations from retrieved chunks, preserving the
    highest-scoring supporting excerpt per (document_name, page_number, source_type).
    """
    seen: dict[tuple[str, int, str], Citation] = {}

    for chunk in chunks:
        key = (chunk.document_name, chunk.page_number, chunk.source_type)
        if key not in seen:
            seen[key] = Citation(
                document_name=chunk.document_name,
                page_number=chunk.page_number,
                source_type=chunk.source_type,
                source_url=chunk.source_url,
                government_department=chunk.government_department,
                relevance_score=round(chunk.score, 4),
                supporting_text=chunk.text,
                doc_id=chunk.doc_id,
            )
        else:
            existing = seen[key]
            if chunk.text not in existing.supporting_text:
                existing.supporting_text = f"{existing.supporting_text}\n\n...\n\n{chunk.text}"
            if chunk.score > existing.relevance_score:
                existing.relevance_score = round(chunk.score, 4)

    return list(seen.values())


@dataclass
class CitationValidationReport:
    """Detailed claim-level and reference-level citation audit."""

    reference_accuracy: float
    completeness: float
    token_overlap_support_rate: float
    claim_support_rate: float
    unsupported_claim_rate: float
    correct_abstention: bool
    verification_method: str = "heuristic_token_overlap"
    issues: list[str] = field(default_factory=list)


_STOPWORDS = {
    "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
    "your", "you", "can", "into", "about", "will", "have", "has", "been",
    "only", "when", "using", "via", "must", "based", "available", "retrieved",
}


def _content_tokens(text: str) -> set[str]:
    return {
        t
        for t in re.findall(r"[a-z0-9\u0900-\u097f]+", (text or "").lower())
        if len(t) >= 3 and t not in _STOPWORDS
    }


def validate_citations(
    answer_text: str,
    retrieved_chunks: list[RetrievedChunk],
    citations: list[Citation],
    is_grounded: bool,
) -> CitationValidationReport:
    """
    Validate citations and answer claims against actual retrieved chunk text.
    """
    issues: list[str] = []
    abstained = "cannot verify" in (answer_text or "").lower()

    if not retrieved_chunks:
        correct_abs = (not is_grounded) and abstained and (len(citations) == 0)
        if not correct_abs:
            issues.append("No retrieved evidence, but system did not abstain cleanly.")
        return CitationValidationReport(
            reference_accuracy=1.0 if not citations else 0.0,
            completeness=1.0,
            token_overlap_support_rate=1.0 if correct_abs else 0.0,
            claim_support_rate=1.0 if correct_abs else 0.0,
            unsupported_claim_rate=0.0 if correct_abs else 1.0,
            correct_abstention=correct_abs,
            verification_method="heuristic_token_overlap",
            issues=issues,
        )

    # 1. Citation reference accuracy (doc_name + page_number must exist in retrieved_chunks)
    valid_refs = {(c.document_name, c.page_number) for c in retrieved_chunks}
    if not citations:
        ref_acc = 0.0
        issues.append("Missing citations for a grounded answer.")
    else:
        matched_refs = sum(
            1 for cit in citations if (cit.document_name, cit.page_number) in valid_refs
        )
        ref_acc = matched_refs / len(citations)
        for cit in citations:
            if (cit.document_name, cit.page_number) not in valid_refs:
                issues.append(
                    f"Invalid citation reference: {cit.document_name} Page {cit.page_number} not in retrieved chunks."
                )

    # 2. Citation completeness (fraction of retrieved docs represented in citations)
    retrieved_docs = {c.document_name for c in retrieved_chunks}
    cited_docs = {cit.document_name for cit in citations}
    completeness = len(retrieved_docs & cited_docs) / max(len(retrieved_docs), 1)
    if completeness < 1.0:
        missing = sorted(retrieved_docs - cited_docs)
        issues.append(f"Incomplete citations; missing retrieved source(s): {', '.join(missing)}.")

    # 3. Claim-to-evidence support across factual sentences in answer_text
    evidence_text = " ".join(c.text for c in retrieved_chunks)
    evidence_tokens = _content_tokens(evidence_text)
    ev_forms = {f.lower() for f in re.findall(r"\bform\s+[0-9]+[a-z]*\b", evidence_text, flags=re.IGNORECASE)}
    ev_amounts = {a.replace(",", "") for a in re.findall(r"(?:rs\.?|inr|₹)\s*([0-9,]+)", evidence_text, flags=re.IGNORECASE)}

    # Strip markdown headings & source lines
    body_lines = [
        ln.strip()
        for ln in (answer_text or "").splitlines()
        if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith("- ")
    ]
    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+", " ".join(body_lines))
        if len(_content_tokens(s)) >= 3
    ]

    if not sentences:
        claim_support = 1.0 if is_grounded else 0.0
    else:
        supported = 0
        for sent in sentences:
            s_toks = _content_tokens(sent)
            overlap = len(s_toks & evidence_tokens) / max(len(s_toks), 1)

            # Detect contradicted form numbers or fee amounts
            s_forms = {f.lower() for f in re.findall(r"\bform\s+[0-9]+[a-z]*\b", sent, flags=re.IGNORECASE)}
            s_amounts = {a.replace(",", "") for a in re.findall(r"(?:rs\.?|inr|₹)\s*([0-9,]+)", sent, flags=re.IGNORECASE)}
            form_contradicted = bool(s_forms and ev_forms and not s_forms.issubset(ev_forms))
            amount_contradicted = bool(s_amounts and ev_amounts and not s_amounts.issubset(ev_amounts))

            if overlap >= 0.35 and not form_contradicted and not amount_contradicted:
                supported += 1
            else:
                issues.append(f"Unsupported or contradicted claim: '{sent[:100]}'")
        claim_support = supported / len(sentences)

    unsupported_rate = round(1.0 - claim_support, 4)
    return CitationValidationReport(
        reference_accuracy=round(ref_acc, 4),
        completeness=round(completeness, 4),
        token_overlap_support_rate=round(claim_support, 4),
        claim_support_rate=round(claim_support, 4),
        unsupported_claim_rate=unsupported_rate,
        correct_abstention=(not abstained) if is_grounded else abstained,
        verification_method="heuristic_token_overlap",
        issues=issues,
    )
