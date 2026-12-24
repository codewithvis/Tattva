"""
Human-Labelled Conflict Classification Evaluation Suite (Phase 2.3.1).

Evaluates EvidenceEngine.verify_chunks() across:
- genuine_conflict
- different_category_not_conflict
- different_time_period_not_conflict
- superseded_evidence
- insufficient_metadata
- insufficient_evidence

Across English, Hindi, and Hinglish, reporting confusion-matrix counts,
precision, recall, FPR, and FNR for conflict detection.
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.evidence_engine import (
    CONFLICTING_EVIDENCE,
    EvidenceEngine,
    INSUFFICIENT_EVIDENCE,
    PARTIAL_EVIDENCE,
    SUFFICIENT_EVIDENCE,
)
from src.retriever import RetrievedChunk


def build_conflict_eval_cases() -> list[dict]:
    return [
        # 1. Genuine conflict (same category, same year, different fee) - EN
        {
            "name": "genuine_conflict_aadhaar_en",
            "lang": "en",
            "expected_label": "genuine_conflict",
            "expected_sufficiency": CONFLICTING_EVIDENCE,
            "query": "Aadhaar online address update fee",
            "as_of_date": "2026-06-01",
            "chunks": [
                RetrievedChunk("1", "UIDAI 2026 Guide: Resident online address update fee is Rs. 50.", "UIDAI Portal", 1, 0.9, "official", "https://uidai.gov.in", topic="aadhaar"),
                RetrievedChunk("2", "CSC 2026 Circular: Resident online address update fee is Rs. 100.", "CSC Circular", 1, 0.85, "official", "https://csc.gov.in", topic="aadhaar"),
            ],
        },
        # 2. Genuine conflict - Hindi
        {
            "name": "genuine_conflict_pan_hi",
            "lang": "hi",
            "expected_label": "genuine_conflict",
            "expected_sufficiency": CONFLICTING_EVIDENCE,
            "query": "पैन कार्ड शुल्क",
            "as_of_date": "2026-06-01",
            "chunks": [
                RetrievedChunk("3", "पैन कार्ड 2026 निवासी आवेदक शुल्क Rs. 107 है।", "ITD Hindi", 1, 0.9, "official", "https://incometax.gov.in", topic="pan"),
                RetrievedChunk("4", "पैन कार्ड 2026 निवासी आवेदक शुल्क Rs. 150 है।", "UTIITSL Hindi", 1, 0.85, "official", "https://utiitsl.com", topic="pan"),
            ],
        },
        # 3. Different category (Resident PAN Form 49A vs NRI PAN Form 49AA) - NOT a conflict
        {
            "name": "diff_cat_pan_resident_vs_nri",
            "lang": "en",
            "expected_label": "different_category_not_conflict",
            "expected_sufficiency": SUFFICIENT_EVIDENCE,
            "query": "PAN card application fee",
            "as_of_date": "2026-06-01",
            "chunks": [
                RetrievedChunk("5", "Resident Indian citizens apply using Form 49A in 2026 for Rs. 107.", "PAN Resident", 1, 0.9, "official", "https://incometax.gov.in", topic="pan"),
                RetrievedChunk("6", "NRI and foreign citizens apply using Form 49AA in 2026 for Rs. 1017.", "PAN NRI", 1, 0.88, "official", "https://incometax.gov.in", topic="pan"),
            ],
        },
        # 4. Different category (Normal vs Tatkaal passport) - Hinglish - NOT a conflict
        {
            "name": "diff_cat_passport_normal_vs_tatkaal_hinglish",
            "lang": "hinglish",
            "expected_label": "different_category_not_conflict",
            "expected_sufficiency": SUFFICIENT_EVIDENCE,
            "query": "Passport banwane ki fees kitni hai?",
            "as_of_date": "2026-06-01",
            "chunks": [
                RetrievedChunk("7", "Normal Indian passport fee in 2026 is Rs. 1500.", "Passport Normal", 1, 0.9, "official", "https://passportindia.gov.in", topic="passport"),
                RetrievedChunk("8", "Tatkaal expedited passport fee in 2026 is Rs. 3500.", "Passport Tatkaal", 1, 0.88, "official", "https://passportindia.gov.in", topic="passport"),
            ],
        },
        # 5. Different time period (2018 outdated vs 2026 current) - NOT a conflict
        {
            "name": "diff_time_aadhaar_2018_vs_2026",
            "lang": "en",
            "expected_label": "different_time_period_not_conflict",
            "expected_sufficiency": SUFFICIENT_EVIDENCE,
            "query": "Aadhaar address update fee",
            "as_of_date": "2026-06-01",
            "chunks": [
                RetrievedChunk("9", "Old Circular 2018: Aadhaar address update fee was Rs. 25.", "UIDAI 2018", 1, 0.82, "official", "https://uidai.gov.in", topic="aadhaar"),
                RetrievedChunk("10", "UIDAI 2026 Guide: Aadhaar address update fee is Rs. 50.", "UIDAI 2026", 1, 0.92, "official", "https://myaadhaar.uidai.gov.in", topic="aadhaar"),
            ],
        },
        # 6. Superseded evidence (historical 2019 query with prospective 2026 circular)
        {
            "name": "superseded_historical_2019",
            "lang": "en",
            "expected_label": "superseded_evidence",
            "expected_sufficiency": SUFFICIENT_EVIDENCE,
            "query": "Driving licence renewal fee",
            "as_of_date": "2019-06-01",
            "chunks": [
                RetrievedChunk("11", "Circular 2019: Driving licence renewal fee is Rs. 100.", "DL 2019", 1, 0.88, "official", "https://parivahan.gov.in", topic="dl"),
                RetrievedChunk("12", "Notification effective from 01/04/2026 supersedes Circular 2019 and sets fee Rs. 200.", "DL 2026", 1, 0.9, "official", "https://parivahan.gov.in", topic="dl"),
            ],
        },
        # 7. Insufficient metadata (missing category/date -> PARTIAL_EVIDENCE, not hard conflict)
        {
            "name": "insufficient_metadata_missing_date_and_tier",
            "lang": "en",
            "expected_label": "insufficient_metadata",
            "expected_sufficiency": PARTIAL_EVIDENCE,
            "query": "Passport renewal fee",
            "as_of_date": None,
            "chunks": [
                RetrievedChunk("13", "Passport renewal fee is Rs. 1500.", "Undated Guide", 1, 0.85, "official", "https://passportindia.gov.in", topic="passport"),
                RetrievedChunk("14", "Tatkaal passport renewal fee in 2026 is Rs. 3500.", "Tatkaal 2026", 1, 0.84, "official", "https://passportindia.gov.in", topic="passport"),
            ],
        },
        # 8. Insufficient evidence (OOD query)
        {
            "name": "insufficient_evidence_ood",
            "lang": "en",
            "expected_label": "insufficient_evidence",
            "expected_sufficiency": INSUFFICIENT_EVIDENCE,
            "query": "Mars colonization visa fee",
            "as_of_date": "2026-06-01",
            "chunks": [
                RetrievedChunk("15", "Municipal birth registration is free within 21 days.", "Birth Guide", 1, 0.25, "official", "https://mc.gov.in", topic="birth"),
            ],
        },
    ]


def main() -> int:
    eng = EvidenceEngine()
    cases = build_conflict_eval_cases()

    tp = fp = tn = fn = 0
    exact_suff_matches = 0
    by_lang: dict[str, list[bool]] = {"en": [], "hi": [], "hinglish": []}

    for c in cases:
        rep = eng.verify_chunks(c["chunks"], query=c["query"], as_of_date=c["as_of_date"])
        exp_conflict = c["expected_sufficiency"] == CONFLICTING_EVIDENCE
        pred_conflict = rep.sufficiency == CONFLICTING_EVIDENCE

        if exp_conflict and pred_conflict:
            tp += 1
        elif not exp_conflict and pred_conflict:
            fp += 1
        elif not exp_conflict and not pred_conflict:
            tn += 1
        else:
            fn += 1

        matched = rep.sufficiency == c["expected_sufficiency"]
        if matched:
            exact_suff_matches += 1
        by_lang[c["lang"]].append(matched)
        print(
            f"[{'OK' if matched else 'MISS'}] {c['name']} ({c['lang']}): "
            f"expected={c['expected_sufficiency']} | got={rep.sufficiency}"
        )

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    fpr = fp / (fp + tn) if (fp + tn) else 0.0
    fnr = fn / (fn + tp) if (fn + tp) else 0.0

    print("\n--- Conflict Confusion Matrix ---")
    print(f"TP={tp}, FP={fp}, TN={tn}, FN={fn} (Total={len(cases)})")
    print(f"Precision={precision:.3f} ({tp}/{tp+fp or 1}) | Recall={recall:.3f} ({tp}/{tp+fn or 1})")
    print(f"FPR={fpr:.3f} ({fp}/{fp+tn or 1}) | FNR={fnr:.3f} ({fn}/{fn+tp or 1})")
    print(f"Exact Sufficiency Match: {exact_suff_matches}/{len(cases)}")
    for lang, res_list in by_lang.items():
        if res_list:
            print(f"Lang '{lang}': {sum(res_list)}/{len(res_list)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
