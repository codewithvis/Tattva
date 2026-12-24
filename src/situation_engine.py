"""
Situation Intelligence Engine for Tattva (Phase E).

Extracts structured real-life situation context from user messages
(intent, jurisdiction, deadlines, urgency, personal circumstances, missing info)
and persists ongoing situations in SQLite.
"""

import json
import re
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Optional

INDIAN_STATES_AND_UTS = [
    "andhra pradesh", "arunachal pradesh", "assam", "bihar", "chhattisgarh",
    "goa", "gujarat", "haryana", "himachal pradesh", "jharkhand", "karnataka",
    "kerala", "madhya pradesh", "maharashtra", "manipur", "meghalaya", "mizoram",
    "nagaland", "odisha", "punjab", "rajasthan", "sikkim", "tamil nadu",
    "telangana", "tripura", "uttar pradesh", "uttarakhand", "west bengal",
    "delhi", "chandigarh", "jammu and kashmir", "ladakh", "puducherry",
]

INTENT_KEYWORDS: dict[str, list[str]] = {
    "driving_licence_renewal": ["driving licence", "driving license", "dl", "renew licence", "parivahan"],
    "passport_application": ["passport", "psk", "tatkaal", "passport seva"],
    "pan_card": ["pan card", "form 49a", "permanent account number"],
    "aadhaar_update": ["aadhaar", "aadhar", "uidai", "address update", "e-aadhaar"],
    "caste_certificate": ["caste certificate", "obc", "sc certificate", "st certificate", "ews"],
    "birth_certificate": ["birth certificate", "birth registration"],
    "voter_id": ["voter id", "epic", "election", "form 6"],
    "insurance_renewal": ["insurance", "policy", "premium", "claim", "expire"],
}

STATE_SPECIFIC_INTENTS = {"driving_licence_renewal", "caste_certificate", "birth_certificate"}


@dataclass
class SituationState:
    """Structured representation of a user's real-life situation."""

    situation_id: str = ""
    title: str = ""
    intent: str = "general_inquiry"
    entities: list[str] = field(default_factory=list)
    location: str = ""
    jurisdiction: str = "India"
    deadlines: list[str] = field(default_factory=list)
    urgency: str = "normal"  # "high" | "medium" | "normal"
    personal_circumstances: list[str] = field(default_factory=list)
    missing_information: list[str] = field(default_factory=list)
    clarification_questions: list[str] = field(default_factory=list)
    requires_personal_docs: bool = False
    requires_action_plan: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


class SituationEngine:
    """Analyzes user messages to extract and maintain real-life situation state."""

    def analyze(self, text: str, existing_situation: Optional[SituationState] = None) -> SituationState:
        lowered = (text or "").lower()
        state = SituationState(
            situation_id=existing_situation.situation_id if existing_situation else str(uuid.uuid4())
        )

        # 1. Intent detection
        detected_intent = existing_situation.intent if existing_situation else "general_inquiry"
        for intent, kws in INTENT_KEYWORDS.items():
            if any(kw in lowered for kw in kws):
                detected_intent = intent
                break
        state.intent = detected_intent
        state.title = detected_intent.replace("_", " ").title()

        # 2. Location / Jurisdiction extraction
        detected_loc = existing_situation.location if existing_situation else ""
        for place in INDIAN_STATES_AND_UTS:
            if place in lowered:
                detected_loc = place.title()
                break
        state.location = detected_loc
        state.jurisdiction = detected_loc if detected_loc else "India"

        # 3. Deadlines & dates
        deadline_patterns = [
            r"\b(next month|this month|next week|this week|tomorrow|today)\b",
            r"\b(within \d+ days?)\b",
            r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b",
            r"\b(\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{2,4})\b",
        ]
        deadlines: list[str] = list(existing_situation.deadlines) if existing_situation else []
        for pat in deadline_patterns:
            for match in re.findall(pat, lowered):
                if match not in deadlines:
                    deadlines.append(match)
        state.deadlines = deadlines

        # 4. Urgency
        if any(w in lowered for w in ("urgent", "tomorrow", "today", "expired", "immediately", "next week")):
            state.urgency = "high"
        elif deadlines or "next month" in lowered:
            state.urgency = "medium"
        else:
            state.urgency = existing_situation.urgency if existing_situation else "normal"

        # 5. Personal circumstances & personal doc need
        circumstances = list(existing_situation.personal_circumstances) if existing_situation else []
        circumstance_markers = {
            "address_change": ["shifted", "moved", "relocated", "new address", "address change"],
            "expired_document": ["expired", "expires", "expiry"],
            "first_time_applicant": ["new ", "first time", "apply for"],
            "senior_or_40_plus": ["above 40", "over 40", "senior citizen"],
        }
        for label, markers in circumstance_markers.items():
            if any(m in lowered for m in markers) and label not in circumstances:
                circumstances.append(label)
        state.personal_circumstances = circumstances

        state.requires_personal_docs = any(
            w in lowered for w in ("my policy", "my insurance", "my document", "my certificate", "when does my")
        )
        state.requires_action_plan = any(
            w in lowered for w in ("how can i", "how do i", "procedure", "steps", "apply", "renew", "checklist", "plan")
        )

        # 6. Missing information & focused clarification questions
        missing: list[str] = []
        clarifications: list[str] = []
        if state.intent in STATE_SPECIFIC_INTENTS and not state.location:
            missing.append("State/Union Territory")
            clarifications.append("Which Indian State or Union Territory are you applying in?")
        if "address_change" in state.personal_circumstances and "address" not in lowered:
            missing.append("Proof of new address availability")
            clarifications.append("Do you already have an updated Proof of Address (e.g., Aadhaar, utility bill, rent agreement)?")

        state.missing_information = missing
        state.clarification_questions = clarifications
        return state


def save_situation_to_db(db, user_id: str, state: SituationState) -> str:
    """
    Persist or update a SituationState in the SQLite `situations` table.
    Enforces strict ownership before updates to prevent cross-user ID collisions.
    """
    if not user_id:
        raise PermissionError("Authenticated user_id is required to save a situation.")

    now = datetime.now(timezone.utc).isoformat()
    sid = state.situation_id or str(uuid.uuid4())
    deadline_str = ", ".join(state.deadlines)
    with db._connect() as conn:
        existing = conn.execute(
            "SELECT user_id FROM situations WHERE id = ?;", (sid,)
        ).fetchone()
        if existing is not None and existing["user_id"] != user_id:
            raise PermissionError(
                "Access denied: situation belongs to a different user."
            )

        conn.execute(
            """
            INSERT INTO situations (id, user_id, title, intent, jurisdiction, deadline, urgency, status, state_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                intent = excluded.intent,
                jurisdiction = excluded.jurisdiction,
                deadline = excluded.deadline,
                urgency = excluded.urgency,
                state_json = excluded.state_json,
                updated_at = excluded.updated_at
            WHERE situations.user_id = excluded.user_id;
            """,
            (
                sid,
                user_id,
                state.title,
                state.intent,
                state.jurisdiction,
                deadline_str,
                state.urgency,
                json.dumps(state.to_dict(), ensure_ascii=False),
                now,
                now,
            ),
        )
    return sid
