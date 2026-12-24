"""
Structured Query Understanding Engine for Tattva (Phase 3, Workstream 3).

Deterministically extracts structured query attributes without inventing
missing values:
- intent, language, entities, document_type, applicant_category,
  jurisdiction, target_year / as_of_date, requested_action, temporal_mode.
"""

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
import re
from typing import Optional

from src.multilingual import detect_and_prepare
from src.situation_engine import INDIAN_STATES_AND_UTS, INTENT_KEYWORDS


@dataclass
class StructuredQuery:
    """Validated structured representation of a user query."""

    original_query: str
    normalized_query: str
    language: str  # "en" | "hi" | "hinglish"
    intent: str = "general_inquiry"
    document_type: str = ""
    applicant_category: str = ""
    jurisdiction: str = ""
    entities: list[str] = field(default_factory=list)
    target_year: Optional[int] = None
    as_of_date: Optional[str] = None
    requested_action: str = "general"
    temporal_mode: str = "current"  # "current" | "historical"

    def to_dict(self) -> dict:
        return asdict(self)


_DOC_TYPE_PATTERNS: dict[str, tuple[str, ...]] = {
    "pan": ("pan", "पैन", "49a", "49aa"),
    "passport": ("passport", "पासपोर्ट", "psk", "tatkaal", "tatkal"),
    "aadhaar": ("aadhaar", "aadhar", "आधार", "uidai", "myaadhaar"),
    "driving_licence": ("driving", "licence", "license", "ड्राइविंग", "लाइसेंस", "parivahan", "rto"),
    "voter_id": ("voter", "epic", "मतदाता", "election"),
    "birth_certificate": ("birth", "जन्म"),
    "caste_certificate": ("caste", "jaati", "जाति", "obc", "sc ", "st ", "ews"),
    "income_certificate": ("income", "आय"),
    "insurance": ("insurance", "बीमा", "policy"),
}


class QueryUnderstandingEngine:
    """Extracts structured query metadata deterministically."""

    CURRENT_YEAR = datetime.now(timezone.utc).year

    @classmethod
    def parse(cls, query: str) -> StructuredQuery:
        raw = (query or "").strip()
        lang_ctx = detect_and_prepare(raw)
        enriched_low = lang_ctx.search_query.lower()

        # 1. Intent
        intent = "general_inquiry"
        for it_name, kws in INTENT_KEYWORDS.items():
            if any(kw in enriched_low for kw in kws):
                intent = it_name
                break

        # 2. Document type
        doc_type = ""
        for dt, pats in _DOC_TYPE_PATTERNS.items():
            if any(p in enriched_low for p in pats):
                doc_type = dt
                break

        # 3. Applicant category (only if explicitly stated)
        applicant_cat = ""
        if any(w in enriched_low for w in ("nri", "foreign", "overseas")):
            applicant_cat = "nri_foreign"
        elif any(w in enriched_low for w in ("minor", "child", "below 18")):
            applicant_cat = "minor"
        elif any(w in enriched_low for w in ("senior", "above 40", "over 40")):
            applicant_cat = "senior"
        elif any(w in enriched_low for w in ("resident", "indian citizen")):
            applicant_cat = "resident"

        # 4. Jurisdiction (only if explicitly stated)
        jurisdiction = ""
        for st in INDIAN_STATES_AND_UTS:
            if st in enriched_low:
                jurisdiction = st.title()
                break

        # 5. Entities (Forms, portals, schemes)
        entities: list[str] = []
        for fm in re.findall(r"\b(form\s*[0-9]+[a-z]*)\b", enriched_low):
            norm_f = re.sub(r"\s+", " ", fm).strip().title()
            if norm_f not in entities:
                entities.append(norm_f)
        for ent in ("pan", "aadhaar", "passport", "uidai", "parivahan", "tatkaal", "epic"):
            if ent in enriched_low and ent.upper() not in entities:
                entities.append(ent.upper())

        # 6. Target year / historical requirement
        target_year: Optional[int] = None
        as_of_date: Optional[str] = None
        temporal_mode = "current"
        yr_match = re.search(r"\b(?:in|as of|during|for|year)\s+(20[1-3][0-9])\b", enriched_low)
        if yr_match:
            target_year = int(yr_match.group(1))
            as_of_date = f"{target_year}-06-01"
            if target_year < cls.CURRENT_YEAR:
                temporal_mode = "historical"

        # 7. Requested action
        action = "general"
        if any(w in enriched_low for w in ("fee", "fees", "cost", "kitna", "paise", "शुल्क", "फीस")):
            action = "fee_inquiry"
        elif any(w in enriched_low for w in ("document", "documents", "chahiye", "दस्तावेज")):
            action = "documents_required"
        elif any(w in enriched_low for w in ("renew", "renewal", "नवीनीकरण")):
            action = "renew"
        elif any(w in enriched_low for w in ("update", "change", "badalna", "अपडेट", "बदलें")):
            action = "update"
        elif any(w in enriched_low for w in ("apply", "banwana", "banaye", "आवेदन", "बनवाएं")):
            action = "apply"

        return StructuredQuery(
            original_query=raw,
            normalized_query=lang_ctx.search_query,
            language=lang_ctx.detected_language,
            intent=intent,
            document_type=doc_type,
            applicant_category=applicant_cat,
            jurisdiction=jurisdiction,
            entities=entities,
            target_year=target_year,
            as_of_date=as_of_date,
            requested_action=action,
            temporal_mode=temporal_mode,
        )
