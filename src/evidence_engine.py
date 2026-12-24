"""
Evidence Verification, Sufficiency & Temporal Reasoning Engine (Phase D + Phase 2.3.1).

Separates:
- Source authority classification (Tier 1..3)
- Explicit temporal applicability (`as_of_date`, prospective/retrospective, expired vs unknown)
- Category-aware conflict detection (service, applicant_category, service_tier, form_type, jurisdiction)
- Evidence Sufficiency decision (`SUFFICIENT_EVIDENCE`, `PARTIAL_EVIDENCE`,
  `CONFLICTING_EVIDENCE`, `INSUFFICIENT_EVIDENCE`)
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Optional

from src.retriever import RetrievedChunk

AUTHORITY_LABELS = {
    1: "Tier 1 — Primary Government Act / Official Portal",
    2: "Tier 2 — Official Citizen Guide / FAQ",
    3: "Tier 3 — User-Uploaded / Unverified Document",
}

SUFFICIENT_EVIDENCE = "SUFFICIENT_EVIDENCE"
PARTIAL_EVIDENCE = "PARTIAL_EVIDENCE"
CONFLICTING_EVIDENCE = "CONFLICTING_EVIDENCE"
INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"

_STOPWORDS = {
    "the", "and", "for", "that", "with", "this", "from", "are", "was",
    "how", "what", "when", "where", "which", "can", "fee", "fees", "portal",
    "apply", "online", "india", "indian", "document", "documents", "date", "dates",
    "please", "explain", "citizen", "inquiry", "regarding", "step",
    "process", "official", "procedure",
    "kaise", "banwana", "banaye", "banwaen", "banwaye", "hai", "hain",
    "kya", "kitna", "lagega", "chahiye", "kare", "karna", "mein", "liye",
    "badalna", "batao", "par", "milega", "obtain", "कैसे", "बनवाएं", "में",
}

_STATES = (
    "haryana", "delhi", "maharashtra", "karnataka", "tamil nadu",
    "uttar pradesh", "kerala", "gujarat", "rajasthan", "punjab",
    "bihar", "west bengal", "telangana", "andhra pradesh",
)

_FOREIGN_JURISDICTIONS = (
    "new york", "dmv", "london", "uk ", "united kingdom", "us ",
    "united states", "h-1b", "canada", "canadian", "australia",
    "australian", "schengen", "paris", "tokyo", "japan",
)


@dataclass
class EvidenceConflict:
    """Represents a detected conflict between two comparable, applicable sources."""

    topic: str
    description: str
    source_a: str
    source_b: str
    resolution_note: str


@dataclass
class VerifiedChunk:
    """A retrieved chunk enriched with authority, temporal, and evidence-role classification."""

    chunk: RetrievedChunk
    authority_level: int
    authority_label: str
    detected_years: list[str] = field(default_factory=list)
    freshness_status: str = "unverified_date"
    evidence_role: str = "supporting"  # supporting | contradictory | superseding | historical | not_yet_effective | potentially_outdated | insufficiently_verified


@dataclass
class EvidenceReport:
    """Aggregated verification & sufficiency report for retrieved chunks."""

    verified_chunks: list[VerifiedChunk] = field(default_factory=list)
    conflicts: list[EvidenceConflict] = field(default_factory=list)
    uncertain_comparisons: list[str] = field(default_factory=list)
    supersession_notices: list[str] = field(default_factory=list)
    sufficiency: str = INSUFFICIENT_EVIDENCE
    sufficiency_reason: str = ""
    overall_confidence: str = "low"  # "high" | "medium" | "low"
    warnings: list[str] = field(default_factory=list)


class EvidenceEngine:
    """Verifies authority, temporal applicability, category-aware conflicts, and sufficiency."""

    CURRENT_YEAR = datetime.now(timezone.utc).year

    @staticmethod
    def classify_authority(chunk: RetrievedChunk) -> tuple[int, str]:
        if chunk.source_type != "official":
            return 3, AUTHORITY_LABELS[3]
        url = (chunk.source_url or "").lower()
        dept = (chunk.government_department or "").lower()
        if ".gov.in" in url or ".nic.in" in url or "ministry" in dept or "uidai" in dept:
            return 1, AUTHORITY_LABELS[1]
        return 2, AUTHORITY_LABELS[2]

    @staticmethod
    def _query_content_tokens(query: str) -> set[str]:
        return {
            t
            for t in re.findall(r"[a-z0-9\u0900-\u097f]+", (query or "").lower())
            if len(t) >= 3 and t not in _STOPWORDS and not re.fullmatch(r"20[1-3][0-9]", t)
        }

    @staticmethod
    def _extract_comparison_dimensions(ch: RetrievedChunk) -> dict[str, str]:
        """Extract structured dimensions for category-aware conflict comparison."""
        combined = f"{ch.document_name} {ch.text}".lower()

        service = (ch.topic or "").strip().lower()
        if not service:
            for svc in ("pan", "passport", "aadhaar", "driving", "voter", "birth", "caste", "income"):
                if svc in combined:
                    service = svc
                    break

        applicant_cat = "unspecified"
        if any(w in combined for w in ("nri", "foreign citizen", "outside india", "overseas")):
            applicant_cat = "nri_foreign"
        elif any(w in combined for w in ("minor", "child", "below 18")):
            applicant_cat = "minor"
        elif any(w in combined for w in ("resident", "indian address", "indian citizen", "adult")):
            applicant_cat = "resident"

        tier = "unspecified"
        if any(w in combined for w in ("tatkaal", "expedited", "urgent")):
            tier = "tatkaal"
        elif "normal" in combined:
            tier = "normal"

        forms = sorted(set(f.lower() for f in re.findall(r"\bform\s+[0-9]+[a-z]*\b", combined)))
        form_type = ",".join(forms) if forms else "unspecified"

        jurisdiction = "India"
        for st in _STATES:
            if st in combined:
                jurisdiction = st
                break

        return {
            "service": service or "general",
            "applicant_category": applicant_cat,
            "service_tier": tier,
            "form_type": form_type,
            "jurisdiction": jurisdiction,
        }

    @classmethod
    def _evaluate_temporal_applicability(
        cls,
        ch: RetrievedChunk,
        target_year: Optional[int],
    ) -> tuple[str, bool, list[str], Optional[str]]:
        """
        Return (freshness_status, is_applicable_for_conflict, detected_years, warning_or_none).
        """
        years = sorted(set(re.findall(r"\b(20[1-3][0-9])\b", ch.text)))
        low_text = ch.text.lower()
        is_retrospective = "retrospective" in low_text or "with effect from" in low_text

        eff_m = re.search(
            r"(?:retrospective(?:ly)?(?:\s+effect)?\s+from|with effect from|effective from)\s+.*?(20[1-3][0-9])",
            low_text,
        )
        eff_year = int(eff_m.group(1)) if eff_m else None

        end_m = re.search(
            r"(?:valid until|valid till|effective until|expired on|expires on)\s+.*?(20[1-3][0-9])",
            low_text,
        )
        end_year = int(end_m.group(1)) if end_m else None

        if not years:
            return (
                "unverified_date",
                True,
                years,
                f"'{ch.document_name}' (Page {ch.page_number}) has no verifiable effective or publication year.",
            )

        min_year = min(int(y) for y in years)
        max_year = max(int(y) for y in years)

        if target_year is not None:
            if is_retrospective and eff_year is not None and eff_year <= target_year:
                return "historical_match", True, years, None
            if eff_year is not None and eff_year > target_year:
                return (
                    "not_yet_effective",
                    False,
                    years,
                    f"'{ch.document_name}' (Page {ch.page_number}) is effective from {eff_year}, after {target_year}.",
                )
            if end_year is not None and end_year < target_year:
                return (
                    "expired",
                    False,
                    years,
                    f"'{ch.document_name}' (Page {ch.page_number}) validity ended in {end_year}, before {target_year}.",
                )
            if max_year > target_year and not (is_retrospective and min_year <= target_year):
                return (
                    "not_yet_effective",
                    False,
                    years,
                    f"'{ch.document_name}' (Page {ch.page_number}) post-dates requested year {target_year}.",
                )
            if target_year >= cls.CURRENT_YEAR and max_year < cls.CURRENT_YEAR - 2:
                return (
                    "potentially_outdated",
                    False,
                    years,
                    f"'{ch.document_name}' (Page {ch.page_number}) references year {max_year}, which may be outdated.",
                )
            return "historical_match", True, years, None

        # No as_of_date specified -> evaluate against CURRENT_YEAR
        if end_year is not None and end_year < cls.CURRENT_YEAR:
            return (
                "expired",
                False,
                years,
                f"'{ch.document_name}' (Page {ch.page_number}) validity ended in {end_year}.",
            )
        if max_year >= cls.CURRENT_YEAR - 2:
            return "current", True, years, None
        return (
            "potentially_outdated",
            False,
            years,
            f"'{ch.document_name}' (Page {ch.page_number}) references year {max_year}, which may be outdated.",
        )

    def verify_chunks(
        self,
        chunks: list[RetrievedChunk],
        query: str = "",
        as_of_date: Optional[str] = None,
        expected_doc_type: str = "",
        expected_applicant_category: str = "",
        expected_jurisdiction: str = "",
    ) -> EvidenceReport:
        if not chunks:
            return EvidenceReport(
                sufficiency=INSUFFICIENT_EVIDENCE,
                sufficiency_reason="No relevant passages retrieved.",
                overall_confidence="low",
            )

        target_year: Optional[int] = None
        if as_of_date:
            yr_m = re.search(r"(20[1-3][0-9])", as_of_date)
            if yr_m:
                target_year = int(yr_m.group(1))

        verified: list[VerifiedChunk] = []
        warnings: list[str] = []
        supersession_notices: list[str] = []
        uncertain_comparisons: list[str] = []
        # Group applicable fee mentions by service -> list of (fee, chunk, auth_level, dims, freshness)
        fee_by_service: dict[str, list[tuple[str, RetrievedChunk, int, dict[str, str], str]]] = {}

        for ch in chunks:
            auth_level, auth_label = self.classify_authority(ch)
            freshness, applicable_for_conflict, years, temp_warn = (
                self._evaluate_temporal_applicability(ch, target_year)
            )
            if temp_warn:
                warnings.append(temp_warn)

            if auth_level == 3:
                warnings.append(
                    f"'{ch.document_name}' (Page {ch.page_number}) is a user-uploaded document "
                    "and has not been verified as an official government source."
                )

            sup_match = re.search(
                r"(?:supersedes|in supersession of|replaces)\s+([A-Za-z0-9\s/\-]{4,60})",
                ch.text,
                flags=re.IGNORECASE,
            )
            if sup_match:
                supersession_notices.append(
                    f"'{ch.document_name}' (Page {ch.page_number}) states it supersedes '{sup_match.group(1).strip()}'."
                )

            if freshness == "not_yet_effective":
                role = "not_yet_effective"
            elif freshness in ("potentially_outdated", "expired"):
                role = "potentially_outdated"
            elif sup_match:
                role = "superseding"
            elif freshness == "historical_match":
                role = "historical"
            elif auth_level == 3 or freshness == "unverified_date":
                role = "insufficiently_verified"
            else:
                role = "supporting"

            if applicable_for_conflict:
                dims = self._extract_comparison_dimensions(ch)
                # Scope conflict detection to chunks matching the query's explicit service/category/jurisdiction
                doc_type_norm = (expected_doc_type or "").lower()
                svc_match = (
                    not doc_type_norm
                    or doc_type_norm.startswith(dims["service"])
                    or dims["service"].startswith(doc_type_norm[:3])
                )
                cat_match = (
                    not expected_applicant_category
                    or dims["applicant_category"] in ("unspecified", expected_applicant_category)
                )
                jur_match = (
                    not expected_jurisdiction
                    or dims["jurisdiction"] in ("India", expected_jurisdiction.lower())
                )
                if svc_match and cat_match and jur_match:
                    for fee_match in re.findall(r"(?:rs\.?|inr|₹)\s*([0-9,]+)", ch.text, flags=re.IGNORECASE):
                        clean_fee = fee_match.replace(",", "")
                        fee_by_service.setdefault(dims["service"], []).append(
                            (clean_fee, ch, auth_level, dims, freshness)
                        )

            verified.append(
                VerifiedChunk(
                    chunk=ch,
                    authority_level=auth_level,
                    authority_label=auth_label,
                    detected_years=years,
                    freshness_status=freshness,
                    evidence_role=role,
                )
            )

        conflicts: list[EvidenceConflict] = []
        conflict_chunk_ids: set[str] = set()
        for service, entries in fee_by_service.items():
            # Compare pairs of entries within the same service
            for i in range(len(entries)):
                for j in range(i + 1, len(entries)):
                    fee_a, ch_a, auth_a, dims_a, fresh_a = entries[i]
                    fee_b, ch_b, auth_b, dims_b, fresh_b = entries[j]
                    if fee_a == fee_b:
                        continue

                    # Different explicit sub-categories or jurisdictions -> NOT a conflict
                    if dims_a["jurisdiction"] != dims_b["jurisdiction"]:
                        continue
                    if (
                        dims_a["applicant_category"] != "unspecified"
                        and dims_b["applicant_category"] != "unspecified"
                        and dims_a["applicant_category"] != dims_b["applicant_category"]
                    ):
                        continue
                    if (
                        dims_a["service_tier"] != "unspecified"
                        and dims_b["service_tier"] != "unspecified"
                        and dims_a["service_tier"] != dims_b["service_tier"]
                    ):
                        continue
                    if (
                        dims_a["form_type"] != "unspecified"
                        and dims_b["form_type"] != "unspecified"
                        and dims_a["form_type"] != dims_b["form_type"]
                    ):
                        continue

                    # If one source has unspecified category/tier/form while the other specifies one,
                    # or one has unverified_date, flag as uncertainty rather than hard conflict.
                    missing_cat_a = (
                        dims_a["applicant_category"] == "unspecified"
                        and dims_b["applicant_category"] != "unspecified"
                    ) or (
                        dims_a["service_tier"] == "unspecified"
                        and dims_b["service_tier"] != "unspecified"
                    )
                    missing_cat_b = (
                        dims_b["applicant_category"] == "unspecified"
                        and dims_a["applicant_category"] != "unspecified"
                    ) or (
                        dims_b["service_tier"] == "unspecified"
                        and dims_a["service_tier"] != "unspecified"
                    )
                    if missing_cat_a or missing_cat_b or (target_year is not None and (fresh_a == "unverified_date" or fresh_b == "unverified_date")):
                        uncertain_comparisons.append(
                            f"Fee difference (Rs. {fee_a} vs Rs. {fee_b}) for '{service}' has missing "
                            f"category or unverified date metadata ({ch_a.document_name} vs {ch_b.document_name})."
                        )
                        continue

                    # Comparable category, jurisdiction, and verified applicability -> genuine conflict
                    conflict_chunk_ids.add(ch_a.chunk_id)
                    conflict_chunk_ids.add(ch_b.chunk_id)
                    primary, secondary = ((ch_a, fee_a), (ch_b, fee_b)) if auth_a <= auth_b else ((ch_b, fee_b), (ch_a, fee_a))
                    conflicts.append(
                        EvidenceConflict(
                            topic=f"Fee discrepancy ({service})",
                            description=f"Different fee amounts found: Rs. {primary[1]} vs Rs. {secondary[1]}.",
                            source_a=f"{primary[0].document_name} (Page {primary[0].page_number})",
                            source_b=f"{secondary[0].document_name} (Page {secondary[0].page_number})",
                            resolution_note=(
                                f"Prioritize higher-authority source '{primary[0].document_name}' "
                                "and inform the user of the discrepancy."
                            ),
                        )
                    )

        if conflict_chunk_ids:
            for vc in verified:
                if vc.chunk.chunk_id in conflict_chunk_ids and vc.evidence_role == "supporting":
                    vc.evidence_role = "contradictory"

        verified.sort(
            key=lambda vc: (
                0 if vc.freshness_status in ("historical_match", "current") else 1,
                vc.authority_level,
                -vc.chunk.score,
            )
        )

        q_low = (query or "").lower()
        combined_text = " ".join(
            f"{vc.chunk.document_name} {vc.chunk.text}".lower() for vc in verified
        )
        foreign_hits = [fk for fk in _FOREIGN_JURISDICTIONS if fk in q_low and fk not in combined_text]
        if foreign_hits:
            return EvidenceReport(
                verified_chunks=verified,
                conflicts=conflicts,
                uncertain_comparisons=list(dict.fromkeys(uncertain_comparisons)),
                supersession_notices=list(dict.fromkeys(supersession_notices)),
                sufficiency=INSUFFICIENT_EVIDENCE,
                sufficiency_reason=(
                    f"Query references foreign jurisdiction/term ({foreign_hits[0].strip()}) "
                    "not covered by the indexed Indian government documents."
                ),
                overall_confidence="low",
                warnings=list(dict.fromkeys(warnings)),
            )

        q_tokens = self._query_content_tokens(query)
        max_score = max(vc.chunk.score for vc in verified)
        token_coverage = (
            sum(1 for t in q_tokens if t in combined_text) / len(q_tokens)
            if q_tokens
            else 1.0
        )

        if q_tokens and token_coverage < 0.25 and max_score < 0.45:
            sufficiency = INSUFFICIENT_EVIDENCE
            reason = "Retrieved passages lack key domain entities/terms from the question."
        elif q_tokens and token_coverage == 0.0:
            sufficiency = INSUFFICIENT_EVIDENCE
            reason = "Zero non-temporal domain-term overlap between query and retrieved passages."
        elif conflicts:
            sufficiency = CONFLICTING_EVIDENCE
            reason = f"Detected {len(conflicts)} conflict(s) across comparable retrieved sources."
        elif uncertain_comparisons or not any(vc.authority_level <= 2 for vc in verified) or token_coverage < 0.5:
            sufficiency = PARTIAL_EVIDENCE
            reason = "Evidence is partial, has missing category/date metadata, or relies on unverified sources."
        else:
            sufficiency = SUFFICIENT_EVIDENCE
            reason = "Verified official evidence covers the core terms of the question."

        confidence = (
            "high"
            if sufficiency == SUFFICIENT_EVIDENCE
            else ("medium" if sufficiency in (PARTIAL_EVIDENCE, CONFLICTING_EVIDENCE) else "low")
        )

        return EvidenceReport(
            verified_chunks=verified,
            conflicts=conflicts,
            uncertain_comparisons=list(dict.fromkeys(uncertain_comparisons)),
            supersession_notices=list(dict.fromkeys(supersession_notices)),
            sufficiency=sufficiency,
            sufficiency_reason=reason,
            overall_confidence=confidence,
            warnings=list(dict.fromkeys(warnings)),
        )
