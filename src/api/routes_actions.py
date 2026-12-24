"""
Action Center, Approval, Execution, Proactive Recommendations, and Notification
routes for `/api/v1/actions` and `/api/v1/notifications`.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from src.api.deps import AppContainer, get_container, get_current_user
from src.api.schemas import (
    ApprovalDecisionRequest,
    CreateAutonomyPolicyRequest,
    ExecuteActionRequest,
    KillSwitchRequest,
    NotificationPreferencesRequest,
    ProposeActionRequest,
    RecommendationFeedbackRequest,
    ReconcileActionRequest,
    SnoozeNotificationRequest,
    UpdateActionParametersRequest,
)

router = APIRouter(prefix="/api/v1", tags=["Actions & Notifications"])


@router.get("/actions/registry")
def get_action_registry(
    _current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {"actions": container.action_service.list_registry()}


@router.get("/actions/recommendations")
def get_recommendations(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "recommendations": container.action_service.list_recommendations(
            user_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
    }


@router.post("/actions", status_code=status.HTTP_201_CREATED)
def propose_action(
    payload: ProposeActionRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        action = container.action_service.propose_action(
            owner_id=current_user["user_id"],
            action_type=payload.action_type,
            title=payload.title,
            parameters=payload.parameters,
            tenant_id=current_user.get("tenant_id", ""),
            description=payload.description,
            reason=payload.reason,
            evidence=payload.evidence,
            scheduled_for=payload.scheduled_for,
            recommendation_id=payload.recommendation_id,
        )
        return {"action": action}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/actions")
def list_actions(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "actions": container.action_service.list_actions(
            owner_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
    }


@router.get("/actions/{action_id}")
def get_action(
    action_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return {
            "action": container.action_service.get_action(
                action_id=action_id,
                owner_id=current_user["user_id"],
                tenant_id=current_user.get("tenant_id", ""),
            )
        }
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.patch("/actions/{action_id}/parameters")
def update_action_parameters(
    action_id: str,
    payload: UpdateActionParametersRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return {
            "action": container.action_service.update_parameters(
                action_id=action_id,
                owner_id=current_user["user_id"],
                parameters=payload.parameters,
                tenant_id=current_user.get("tenant_id", ""),
            )
        }
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/actions/{action_id}/approval")
def decide_action_approval(
    action_id: str,
    payload: ApprovalDecisionRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return {
            "action": container.action_service.decide_approval(
                action_id=action_id,
                owner_id=current_user["user_id"],
                decision=payload.decision,
                tenant_id=current_user.get("tenant_id", ""),
            )
        }
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/actions/{action_id}/execute")
def execute_action(
    action_id: str,
    request: Request,
    payload: ExecuteActionRequest | None = None,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    corr_id = getattr(request.state, "request_id", "")
    try:
        return {
            "action": container.action_service.execute_action(
                action_id=action_id,
                owner_id=current_user["user_id"],
                tenant_id=current_user.get("tenant_id", ""),
                simulate_uncertain=bool(payload.simulate_uncertain) if payload else False,
                correlation_id=corr_id,
            )
        }
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/actions/{action_id}/reconcile")
def reconcile_action(
    action_id: str,
    payload: ReconcileActionRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    corr_id = getattr(request.state, "request_id", "")
    try:
        return {
            "action": container.action_service.reconcile_action(
                action_id=action_id,
                owner_id=current_user["user_id"],
                outcome=payload.outcome,
                note=payload.note,
                evidence_ref=payload.evidence_ref,
                tenant_id=current_user.get("tenant_id", ""),
                correlation_id=corr_id,
            )
        }
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/actions/run-scheduled")
def run_due_scheduled_actions(
    request: Request,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    corr_id = getattr(request.state, "request_id", "")
    executed = container.action_service.run_due_scheduled_actions(
        owner_id=current_user["user_id"],
        tenant_id=current_user.get("tenant_id", ""),
        correlation_id=corr_id,
    )
    return {"executed_count": len(executed), "actions": executed}


@router.post("/actions/recommendations/{rec_key}/feedback")
def submit_recommendation_feedback(
    rec_key: str,
    payload: RecommendationFeedbackRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        fb = container.action_service.record_recommendation_feedback(
            user_id=current_user["user_id"],
            recommendation_key=rec_key,
            decision=payload.decision,
            reason=payload.reason,
            evidence_hash=payload.evidence_hash,
            suppress_days=payload.suppress_days,
            tenant_id=current_user.get("tenant_id", ""),
        )
        return {"feedback": fb}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/audit")
def list_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    correlation_id: str = Query(default=""),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "audit_logs": container.action_service.list_audit_logs(
            user_id=current_user["user_id"],
            limit=limit,
            correlation_id=correlation_id,
            tenant_id=current_user.get("tenant_id", ""),
        )
    }


@router.get("/actions/recommendations/metrics")
def get_recommendation_metrics(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return container.action_service.get_recommendation_metrics(
        user_id=current_user["user_id"],
        tenant_id=current_user.get("tenant_id", ""),
    )


@router.get("/autonomy/policies")
def list_autonomy_policies(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "policies": container.action_service.list_autonomy_policies(
            owner_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
    }


@router.post("/autonomy/policies", status_code=status.HTTP_201_CREATED)
def create_autonomy_policy(
    payload: CreateAutonomyPolicyRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        pol = container.action_service.create_autonomy_policy(
            owner_id=current_user["user_id"],
            action_type=payload.action_type,
            max_risk_level=payload.max_risk_level,
            max_daily_executions=payload.max_daily_executions,
            max_daily_spend=payload.max_daily_spend,
            resource_scope=payload.resource_scope,
            expires_in_hours=payload.expires_in_hours,
            explicit_confirmation=payload.explicit_confirmation,
            tenant_id=current_user.get("tenant_id", ""),
        )
        return {"policy": pol}
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete("/autonomy/policies/{policy_id}")
def revoke_autonomy_policy(
    policy_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        pol = container.action_service.revoke_autonomy_policy(
            policy_id=policy_id,
            owner_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
        return {"policy": pol}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/autonomy/kill-switch")
def get_autonomy_kill_switch(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return container.action_service.get_kill_switch(user_id=current_user["user_id"])


@router.post("/autonomy/kill-switch")
def set_autonomy_kill_switch(
    payload: KillSwitchRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    if payload.scope == "global" and current_user.get("role") != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator role required for global kill switch.")
    scope_key = "global" if payload.scope == "global" else f"user:{current_user['user_id']}"
    return container.action_service.set_kill_switch(
        scope_key=scope_key,
        enabled=payload.enabled,
        actor_id=current_user["user_id"],
    )


@router.get("/notifications")
def list_notifications(
    unread_only: bool = Query(default=False),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "notifications": container.action_service.list_notifications(
            user_id=current_user["user_id"],
            unread_only=unread_only,
        )
    }


@router.post("/notifications/check")
def run_proactive_checks(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return container.action_service.run_proactive_checks(
        user_id=current_user["user_id"],
        tenant_id=current_user.get("tenant_id", ""),
    )


@router.post("/notifications/{notif_id}/read")
def mark_notification_read(
    notif_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    ok = container.action_service.mark_notification_read(current_user["user_id"], notif_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return {"read": True, "notification_id": notif_id}


@router.post("/notifications/{notif_id}/dismiss")
def dismiss_notification(
    notif_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    ok = container.action_service.dismiss_notification(current_user["user_id"], notif_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return {"dismissed": True, "notification_id": notif_id}


@router.post("/notifications/{notif_id}/snooze")
def snooze_notification(
    notif_id: str,
    payload: SnoozeNotificationRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    ok = container.action_service.snooze_notification(
        current_user["user_id"], notif_id, payload.snooze_until
    )
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return {"snoozed": True, "notification_id": notif_id}


@router.get("/notifications/preferences")
def get_notification_preferences(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "preferences": container.action_service.get_preferences(
            user_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
    }


@router.put("/notifications/preferences")
def update_notification_preferences(
    payload: NotificationPreferencesRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "preferences": container.action_service.update_preferences(
            user_id=current_user["user_id"],
            proactive_enabled=payload.proactive_enabled,
            quiet_hours_start=payload.quiet_hours_start,
            quiet_hours_end=payload.quiet_hours_end,
            max_daily_notifications=payload.max_daily_notifications,
            tenant_id=current_user.get("tenant_id", ""),
        )
    }
