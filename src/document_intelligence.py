"""
Document Intelligence Engine for Tattva (Phase F + Phase 5 Semantic Date Classification).

Classifies personal & official documents, extracts structured facts
(classified dates, financial terms, obligations, exclusions, risk flags)
with page-level provenance, and never blindly treats the first date as an expiry date.
"""

import re
from dataclasses import dataclass, field, asdict
from typing import Optional

from src.document_loader import PageDocument


@dataclass
class ExtractedFact:
    """A single extracted fact tied to an exact document page."""

    fact_type: str  # "date" | "financial" | "obligation" | "exclusion" | "risk"
    value: str
    document_name: str
    page_number: int
    is_ai_interpretation: bool = False


@dataclass
class DateClassification:
    """Semantically classified date with page provenance and confidence."""

    date_type: str  # expiry_date | valid_until | renewal_date | payment_deadline | application_deadline | issue_date | birth_date | other_date
    value: str
    page_number: int
    evidence_text: str
    confidence: str  # "high" | "medium" | "low"


@dataclass
class DocumentAnalysis:
    """Structured analysis of a multi-page document."""

    document_name: str
    category: str
    total_pages: int
    summary: str
    important_dates: list[ExtractedFact] = field(default_factory=list)
    classified_dates: list[DateClassification] = field(default_factory=list)
    confirmed_expiry_date: Optional[DateClassification] = None
    confirmed_publication_date: Optional[DateClassification] = None
    confirmed_effective_date: Optional[DateClassification] = None
    confirmed_amendment_date: Optional[DateClassification] = None
    supersedes_reference: str = ""
    issuing_authority: str = ""
    jurisdiction: str = "India"
    expiry_clarification_needed: bool = False
    financial_terms: list[ExtractedFact] = field(default_factory=list)
    obligations: list[ExtractedFact] = field(default_factory=list)
    exclusions: list[ExtractedFact] = field(default_factory=list)
    risk_flags: list[ExtractedFact] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


CATEGORY_KEYWORDS = {
    "insurance_policy": ["policy", "premium", "sum insured", "claim", "insurer", "nominee"],
    "vehicle_document": ["driving licence", "registration certificate", "chassis", "parivahan", "rto"],
    "certificate": ["certificate", "caste", "birth", "domicile", "income", "marriage"],
    "financial_statement": ["bank", "account", "ifsc", "tax", "pan", "itr", "balance"],
    "notice": ["notice", "penalty", "summons", "compliance", "due date"],
    "bill_receipt": ["invoice", "receipt", "bill", "amount paid", "gst"],
}

DATE_CONTEXT_RULES: list[tuple[str, tuple[str, ...], str]] = [
    ("certificate_expiry", ("certificate expires", "certificate expiry"), "high"),
    ("expiry_date", ("expiry date", "date of expiry", "expires on", "expired on", "expiry:"), "high"),
    ("effective_until", ("valid until", "valid till", "valid upto", "valid up to", "validity up to", "valid through", "effective until"), "high"),
    ("supersession_date", ("superseded on", "supersession date", "superseded w.e.f"), "high"),
    ("notification_date", ("notification dated", "notified on", "gazette dated"), "high"),
    ("publication_date", ("published on", "publication date", "date of publication"), "high"),
    ("effective_from", ("effective from", "effective date", "comes into force", "with effect from", "w.e.f"), "high"),
    ("amendment_date", ("amended on", "amendment date", "revised on", "modified on"), "high"),
    ("renewal_date", ("renewal date", "renewal due", "due for renewal", "renew before", "renew by"), "medium"),
    ("payment_deadline", ("payment due", "pay before", "pay by", "last date for payment", "due date"), "medium"),
    ("application_deadline", ("last date to apply", "application deadline", "submit before", "closing date"), "medium"),
    ("issue_date", ("issued on", "date of issue", "issue date", "commencement date", "start date"), "high"),
    ("birth_date", ("date of birth", "dob", "born on"), "high"),
]


class DocumentIntelligenceEngine:
    """Extracts structured facts, semantic dates, and risk flags from PDF pages."""

    @staticmethod
    def classify_document(full_text: str) -> str:
        lowered = (full_text or "").lower()
        best_cat = "general"
        best_hits = 0
        for cat, kws in CATEGORY_KEYWORDS.items():
            hits = sum(1 for kw in kws if kw in lowered)
            if hits > best_hits:
                best_hits = hits
                best_cat = cat
        return best_cat

    @staticmethod
    def classify_date_context(sentence: str, date_str: str, page_number: int) -> DateClassification:
        s_low = sentence.lower()
        for dtype, keywords, conf in DATE_CONTEXT_RULES:
            if any(kw in s_low for kw in keywords):
                return DateClassification(
                    date_type=dtype,
                    value=date_str.strip(),
                    page_number=page_number,
                    evidence_text=sentence[:180],
                    confidence=conf,
                )
        return DateClassification(
            date_type="other_date",
            value=date_str.strip(),
            page_number=page_number,
            evidence_text=sentence[:180],
            confidence="low",
        )

    def analyze_pages(self, pages: list[PageDocument]) -> DocumentAnalysis:
        if not pages:
            return DocumentAnalysis(
                document_name="Empty",
                category="general",
                total_pages=0,
                summary="No text pages available.",
            )

        doc_name = pages[0].document_name
        combined_text = "\n".join(p.text for p in pages)
        category = self.classify_document(combined_text)

        dates: list[ExtractedFact] = []
        classified_dates: list[DateClassification] = []
        financials: list[ExtractedFact] = []
        obligations: list[ExtractedFact] = []
        exclusions: list[ExtractedFact] = []
        risks: list[ExtractedFact] = []

        date_pattern = re.compile(
            r"\b(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{2,4})\b",
            re.IGNORECASE,
        )
        money_pattern = re.compile(
            r"(?:Rs\.?|INR|₹)\s*[0-9,]+(?:\.[0-9]{1,2})?",
            re.IGNORECASE,
        )

        for page in pages:
            sentences = re.split(r"(?<!\bRs\.)(?<!\bNo\.)(?<=[.!?])\s+|\n+", page.text)
            for sent in sentences:
                s = sent.strip()
                if len(s) < 8:
                    continue
                s_low = s.lower()

                for d_match in date_pattern.findall(s):
                    cls_date = self.classify_date_context(s, d_match, page.page_number)
                    classified_dates.append(cls_date)
                    dates.append(
                        ExtractedFact(
                            "date",
                            f"[{cls_date.date_type}] {d_match} — {s[:120]}",
                            doc_name,
                            page.page_number,
                        )
                    )

                for m_match in money_pattern.findall(s):
                    financials.append(
                        ExtractedFact("financial", f"{m_match} — {s[:120]}", doc_name, page.page_number)
                    )

                if any(k in s_low for k in ("must ", "shall ", "required to", "mandatory")):
                    obligations.append(
                        ExtractedFact("obligation", s[:180], doc_name, page.page_number)
                    )

                if any(k in s_low for k in ("not covered", "excluded", "exclusion", "except ")):
                    exclusions.append(
                        ExtractedFact("exclusion", s[:180], doc_name, page.page_number)
                    )

                if any(k in s_low for k in ("penalty", "late fee", "expire", "lapse", "void", "cancel")):
                    risks.append(
                        ExtractedFact("risk", s[:180], doc_name, page.page_number, is_ai_interpretation=True)
                    )

        # Only confirm each lifecycle date when explicit high-confidence context is found
        def _first_confirmed(dtypes: tuple[str, ...]) -> Optional[DateClassification]:
            return next(
                (cd for cd in classified_dates if cd.date_type in dtypes and cd.confidence == "high"),
                None,
            )

        confirmed_expiry = _first_confirmed(("expiry_date", "effective_until", "certificate_expiry"))
        confirmed_pub = _first_confirmed(("publication_date", "notification_date"))
        confirmed_eff = _first_confirmed(("effective_from",))
        confirmed_amd = _first_confirmed(("amendment_date",))
        clarification_needed = bool(classified_dates and confirmed_expiry is None)

        # Detect explicit supersession references without guessing
        supersedes_ref = ""
        sup_match = re.search(
            r"(?:supersedes|in supersession of|replaces)\s+([A-Za-z0-9\s/\-]{4,80})",
            combined_text,
            flags=re.IGNORECASE,
        )
        if sup_match:
            supersedes_ref = sup_match.group(1).strip(" .,\n")

        issuing_auth = pages[0].government_department or ""
        jurisdiction = "India"
        for st_name in ("haryana", "delhi", "maharashtra", "karnataka", "tamil nadu", "uttar pradesh", "kerala", "gujarat"):
            if st_name in combined_text.lower():
                jurisdiction = st_name.title()
                break

        summary_sentences = [p.text.split(".")[0].strip() for p in pages[:2] if p.text.strip()]
        summary = ". ".join(s for s in summary_sentences if s)[:400]

        return DocumentAnalysis(
            document_name=doc_name,
            category=category,
            total_pages=len(pages),
            summary=summary,
            important_dates=dates[:15],
            classified_dates=classified_dates[:20],
            confirmed_expiry_date=confirmed_expiry,
            confirmed_publication_date=confirmed_pub,
            confirmed_effective_date=confirmed_eff,
            confirmed_amendment_date=confirmed_amd,
            supersedes_reference=supersedes_ref,
            issuing_authority=issuing_auth,
            jurisdiction=jurisdiction,
            expiry_clarification_needed=clarification_needed,
            financial_terms=financials[:15],
            obligations=obligations[:15],
            exclusions=exclusions[:15],
            risk_flags=risks[:15],
        )

    @staticmethod
    def compare_analyses(a: DocumentAnalysis, b: DocumentAnalysis) -> dict:
        """Compare two analyzed documents across dates, financial terms, and risks."""
        return {
            "document_a": a.document_name,
            "document_b": b.document_name,
            "categories": {a.document_name: a.category, b.document_name: b.category},
            "financial_terms_count": {
                a.document_name: len(a.financial_terms),
                b.document_name: len(b.financial_terms),
            },
            "risk_flags_count": {
                a.document_name: len(a.risk_flags),
                b.document_name: len(b.risk_flags),
            },
            "unique_risks_a": [r.value for r in a.risk_flags[:5]],
            "unique_risks_b": [r.value for r in b.risk_flags[:5]],
        }
