"""
Pydantic v2 request and response schemas for TATTVA API `/api/v1/`.
"""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    error: str
    detail: str
    request_id: str = ""


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64)
    password: str = Field(..., min_length=8, max_length=256)
    display_name: str = Field("", max_length=128)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=256)


class UserResponse(BaseModel):
    user_id: str
    username: str
    display_name: str
    role: str
    tenant_id: str


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in_hours: int
    user: UserResponse


class CreateConversationRequest(BaseModel):
    title: str = Field("New Conversation", min_length=1, max_length=200)


class ConversationResponse(BaseModel):
    id: str
    title: str
    user_id: str
    tenant_id: str = ""
    created_at: str
    updated_at: str


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    conversation_id: str | None = None
    include_private_docs: bool = True
    persist_turn: bool = True


class AskResponse(BaseModel):
    conversation_id: str | None = None
    question: str
    answer: str
    citations: list[dict[str, Any]] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    verification_method: str = "heuristic_token_overlap"
    situation: dict[str, Any] | None = None
    agents_invoked: list[str] = Field(default_factory=list)
    context_used: list[dict[str, Any]] = Field(default_factory=list)
    context_warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    tenant_id: str = ""


class CreateMemoryRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    category: str = Field("context", max_length=40)
    memory_type: Literal["explicit", "candidate", "temporary", "derived"] = "explicit"
    importance: float = Field(0.6, ge=0.0, le=1.0)
    valid_from: str = Field("", max_length=32)
    valid_until: str = Field("", max_length=32)
    sensitivity: Literal["standard", "sensitive", "restricted"] = "standard"
    access_scope: Literal["personal", "tenant_shared", "permission_shared"] = "personal"
    source_type: str = Field("user", max_length=32)
    source_ref: str = Field("", max_length=128)
    attributes: dict[str, Any] = Field(default_factory=dict)


class CorrectMemoryRequest(BaseModel):
    new_content: str = Field(..., min_length=1, max_length=2000)
    preserve_history: bool = True
    valid_from: str = Field("", max_length=32)


class CreateContextEdgeRequest(BaseModel):
    subject_type: str = Field(..., min_length=1, max_length=40)
    subject_name: str = Field(..., min_length=1, max_length=120)
    predicate: str = Field(..., min_length=1, max_length=64)
    object_type: str = Field(..., min_length=1, max_length=40)
    object_name: str = Field(..., min_length=1, max_length=120)
    provenance_type: str = Field("user", max_length=32)
    provenance_id: str = Field("", max_length=128)
    access_scope: Literal["personal", "tenant_shared", "permission_shared"] = "personal"


class SharePermissionRequest(BaseModel):
    memory_id: str = Field(..., min_length=1, max_length=128)
    principal_id: str = Field(..., min_length=1, max_length=128)
    permission: Literal["read"] = "read"


class ProposeActionRequest(BaseModel):
    action_type: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    parameters: dict[str, Any] = Field(default_factory=dict)
    description: str = Field("", max_length=1000)
    reason: str = Field("", max_length=1000)
    evidence: list[str] = Field(default_factory=list)
    scheduled_for: str = Field("", max_length=32)
    recommendation_id: str = Field("", max_length=128)


class UpdateActionParametersRequest(BaseModel):
    parameters: dict[str, Any] = Field(default_factory=dict)


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approve", "reject", "cancel", "revoke"]


class ExecuteActionRequest(BaseModel):
    simulate_uncertain: bool = False


class NotificationPreferencesRequest(BaseModel):
    proactive_enabled: bool = True
    quiet_hours_start: str = Field("", max_length=10)
    quiet_hours_end: str = Field("", max_length=10)
    max_daily_notifications: int = Field(10, ge=1, le=100)


class SnoozeNotificationRequest(BaseModel):
    snooze_until: str = Field(..., min_length=1, max_length=32)


class ReconcileActionRequest(BaseModel):
    outcome: Literal["confirmed_success", "confirmed_failure", "unresolved"]
    note: str = Field(..., min_length=1, max_length=500)
    evidence_ref: str = Field("", max_length=200)


class RecommendationFeedbackRequest(BaseModel):
    decision: Literal["accepted", "dismissed", "rejected", "helpful"]
    reason: str = Field("", max_length=500)
    evidence_hash: str = Field("", max_length=64)
    suppress_days: int = Field(7, ge=1, le=30)


class UpdateTaskStatusRequest(BaseModel):
    status: Literal["pending", "in_progress", "completed", "skipped"]


class CreateWebhookConnectorRequest(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=120)
    endpoint_url: str = Field(..., min_length=8, max_length=500)
    signing_secret: str = Field(..., min_length=16, max_length=256)
    receipt_signing_secret: str = Field("", max_length=256)
    key_version: int = Field(1, ge=1, le=100)
    credential_expires_at: str = Field("", max_length=32)


class RotateConnectorKeyRequest(BaseModel):
    new_key_version: int = Field(..., ge=1, le=100)


class RotateReceiptKeyRequest(BaseModel):
    new_receipt_secret: str = Field(..., min_length=16, max_length=256)
    new_key_version: int = Field(1, ge=1, le=100)
    grace_hours: int = Field(24, ge=0, le=168)


class CreateAutonomyPolicyRequest(BaseModel):
    action_type: str = Field(..., min_length=1, max_length=64)
    max_risk_level: int = Field(1, ge=0, le=1)
    max_daily_executions: int = Field(5, ge=1, le=100)
    max_daily_spend: float = Field(0.0, ge=0.0)
    resource_scope: str = Field("*", max_length=128)
    expires_in_hours: int = Field(168, ge=1, le=8760)
    explicit_confirmation: bool = False


class KillSwitchRequest(BaseModel):
    enabled: bool
    scope: Literal["user", "global"] = "user"


class DeleteModeQuery(BaseModel):
    mode: Literal["standard", "privacy"] = "standard"
