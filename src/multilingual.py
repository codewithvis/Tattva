"""
Multilingual & Cross-Language Retrieval Module for Tattva (Phase L + Phase 3).

Supports English, Hindi (Devanagari), and Hinglish (Romanized Hindi):
- Transliteration & spelling variant normalization (aadhar->aadhaar, lisence->licence, etc.)
- Regional terminology & conversational Hinglish expansion
- Bidirectional Hindi <-> English government-domain query enrichment
- Preserves official Indian legal/form terminology (Form 49A, PAN, UIDAI, etc.)
"""

from dataclasses import dataclass
import re

SPELLING_AND_TRANSLIT_MAP: dict[str, str] = {
    "aadhar": "aadhaar",
    "adhar": "aadhaar",
    "lisence": "licence",
    "laicence": "licence",
    "license": "licence",
    "pasport": "passport",
    "renual": "renewal",
    "renewel": "renewal",
    "tatkal": "tatkaal",
    "votar": "voter",
    "cast": "caste",
    "tehsil": "tehsildar तहसीलदार",
    "tehsildar": "तहसीलदार",
    "portal": "पोर्टल",
    "patwari": "revenue",
    "nagarpalika": "municipal",
    "panchayat": "gram panchayat",
}

HINGLISH_MARKERS = {
    "kaise", "kya", "kab", "kahan", "kaun", "chahiye", "banaye", "banwana",
    "banwaen", "banwaye", "kare", "karna", "hai", "hain", "mera", "meri",
    "ka", "ki", "ke", "liye", "mein", "batao", "bataye", "fees", "kitna",
    "kitne", "paise", "lagta", "lagega", "pata", "milega", "jana", "hoga",
}

HINGLISH_TO_ENGLISH_HINTS: dict[str, str] = {
    "banwana": "apply",
    "banaye": "apply",
    "banwaen": "apply",
    "banwaye": "apply",
    "kaise": "how to",
    "chahiye": "required documents",
    "kya": "what",
    "kitna": "how much fee",
    "kitne": "how much fee",
    "paise": "fee",
    "lagta": "fee",
    "fees": "fee",
    "karna": "process",
    "badalna": "update change",
    "renew": "renew renewal",
    "pata": "address",
    "jaati": "caste",
    "janam": "birth",
    "praman": "certificate",
    "patra": "certificate",
    "milega": "obtain",
}

HINDI_TO_ENGLISH_HINTS: dict[str, str] = {
    "पैन": "pan permanent account number",
    "कार्ड": "card",
    "पासपोर्ट": "passport",
    "आधार": "aadhaar uidai",
    "ड्राइविंग": "driving",
    "लाइसेंस": "licence",
    "नवीनीकरण": "renewal renew",
    "शुल्क": "fee",
    "फीस": "fee",
    "दस्तावेज": "documents required",
    "जन्म": "birth",
    "प्रमाण": "certificate",
    "पत्र": "certificate",
    "जाति": "caste",
    "मतदाता": "voter epic",
    "कैसे": "how to",
    "बनवाएं": "apply",
    "आवेदन": "apply application",
    "पता": "address",
    "बदलें": "update change",
    "अपडेट": "update",
    "हरियाणा": "haryana",
    "बीमा": "insurance policy",
    "समाप्ति": "expiry expire",
    "तत्काल": "tatkaal",
}

ENGLISH_TO_HINDI_HINTS: dict[str, str] = {
    "pan": "पैन कार्ड",
    "passport": "पासपोर्ट",
    "aadhaar": "आधार",
    "driving": "ड्राइविंग",
    "licence": "लाइसेंस",
    "renewal": "नवीनीकरण",
    "renew": "नवीनीकरण",
    "fee": "शुल्क फीस",
    "documents": "दस्तावेज",
    "birth": "जन्म",
    "certificate": "प्रमाण पत्र",
    "caste": "जाति",
    "voter": "मतदाता",
    "apply": "आवेदन",
    "address": "पता",
    "update": "अपडेट",
    "insurance": "बीमा",
    "tatkaal": "तत्काल",
}


@dataclass
class LanguageContext:
    """Detected language and cross-language enriched search query."""

    detected_language: str  # "en" | "hi" | "hinglish"
    original_query: str
    search_query: str
    response_instruction: str


def _normalize_translit_and_forms(text: str) -> str:
    # Normalize "form49a" / "form49aa" -> "form 49a" / "form 49aa"
    normalized = re.sub(r"\bform([0-9]+[a-z]*)\b", r"form \1", text, flags=re.IGNORECASE)
    tokens = normalized.split()
    out: list[str] = []
    for tok in tokens:
        clean = re.sub(r"[^a-zA-Z0-9\u0900-\u097F]", "", tok).lower()
        out.append(tok)
        if clean in SPELLING_AND_TRANSLIT_MAP:
            out.append(SPELLING_AND_TRANSLIT_MAP[clean])
    return " ".join(out)


def detect_and_prepare(query: str) -> LanguageContext:
    """Detect English, Hindi (Devanagari), or Hinglish and enrich search_query."""
    raw = (query or "").strip()
    text = _normalize_translit_and_forms(raw)

    # 1. Hindi (Devanagari Unicode block \u0900-\u097F)
    if re.search(r"[\u0900-\u097F]", text):
        hi_tokens = re.findall(r"[\u0900-\u097F]+", text)
        en_hints = [
            HINDI_TO_ENGLISH_HINTS[t] for t in hi_tokens if t in HINDI_TO_ENGLISH_HINTS
        ]
        search_q = f"{text} {' '.join(en_hints)}".strip()
        return LanguageContext(
            detected_language="hi",
            original_query=raw,
            search_query=search_q,
            response_instruction=(
                "Respond in clear, simple Hindi (Devanagari), while preserving "
                "official English form names and portal terms (e.g. Form 49A, PAN, UIDAI)."
            ),
        )

    # 2. Hinglish (Romanized Hindi)
    tokens = re.findall(r"[a-z]+", text.lower())
    hinglish_hits = sum(1 for tok in tokens if tok in HINGLISH_MARKERS)

    if hinglish_hits >= 2:
        en_terms = [
            HINGLISH_TO_ENGLISH_HINTS[t] for t in tokens if t in HINGLISH_TO_ENGLISH_HINTS
        ]
        hi_terms = [
            ENGLISH_TO_HINDI_HINTS[t] for t in tokens if t in ENGLISH_TO_HINDI_HINTS
        ]
        search_q = f"{text} {' '.join(en_terms)} {' '.join(hi_terms)}".strip()
        return LanguageContext(
            detected_language="hinglish",
            original_query=raw,
            search_query=search_q,
            response_instruction=(
                "The user asked in Hinglish. Respond in clear, easy-to-understand "
                "Hinglish or simple English, preserving official form numbers and terms."
            ),
        )

    # 3. English (enrich with Hindi terms for cross-language retrieval against Hindi docs)
    hi_hints = [ENGLISH_TO_HINDI_HINTS[t] for t in tokens if t in ENGLISH_TO_HINDI_HINTS]
    search_q = f"{text} {' '.join(hi_hints)}".strip() if hi_hints else text
    return LanguageContext(
        detected_language="en",
        original_query=raw,
        search_query=search_q,
        response_instruction="",
    )
