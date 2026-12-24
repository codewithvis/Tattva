"""
Intelligence, Situations, Memory, Workflows, and Lineage routes for `/api/v1/intelligence`.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status

from src.api.deps import AppContainer, get_container, get_current_user
from src.api.schemas import (
    AskRequest,
    AskResponse,
    CorrectMemoryRequest,
    CreateContextEdgeRequest,
    CreateMemoryRequest,
    SharePermissionRequest,
    UpdateTaskStatusRequest,
)

router = APIRouter(prefix="/api/v1/intelligence", tags=["Intelligence"])


@router.post("/ask", response_model=AskResponse)
def ask_question(
    payload: AskRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.intelligence_service.ask(
            user_id=current_user["user_id"],
            question=payload.question,
            conversation_id=payload.conversation_id,
            tenant_id=current_user.get("tenant_id", ""),
            include_private_docs=payload.include_private_docs,
            persist_turn=payload.persist_turn,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/situations")
def list_situations(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "situations": container.intelligence_service.list_situations(
            current_user["user_id"], tenant_id=current_user.get("tenant_id", "")
        )
    }


@router.post("/memories", status_code=status.HTTP_201_CREATED)
def create_memory(
    payload: CreateMemoryRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        mem = container.intelligence_service.create_memory(
            user_id=current_user["user_id"],
            content=payload.content,
            category=payload.category,
            memory_type=payload.memory_type,
            importance=payload.importance,
            tenant_id=current_user.get("tenant_id", ""),
            valid_from=payload.valid_from,
            valid_until=payload.valid_until,
            sensitivity=payload.sensitivity,
            access_scope=payload.access_scope,
            source_type=payload.source_type,
            source_ref=payload.source_ref,
            attributes=payload.attributes,
        )
        return {"memory": mem}
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/memories")
def list_memories(
    q: str = Query(default=""),
    category: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    include_candidates: bool = Query(default=True),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "memories": container.intelligence_service.list_memories(
            user_id=current_user["user_id"],
            query=q,
            category=category,
            status=status_filter,
            tenant_id=current_user.get("tenant_id", ""),
            include_candidates=include_candidates,
        )
    }


@router.post("/memories/{memory_id}/confirm")
def confirm_memory(
    memory_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return {"memory": container.intelligence_service.confirm_memory(current_user["user_id"], memory_id)}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/memories/{memory_id}/reject")
def reject_memory(
    memory_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return {"memory": container.intelligence_service.reject_memory(current_user["user_id"], memory_id)}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.patch("/memories/{memory_id}")
def correct_memory(
    memory_id: str,
    payload: CorrectMemoryRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        updated = container.intelligence_service.correct_memory(
            user_id=current_user["user_id"],
            memory_id=memory_id,
            new_content=payload.new_content,
            preserve_history=payload.preserve_history,
            valid_from=payload.valid_from,
        )
        return {"memory": updated}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/memories/{memory_id}/provenance")
def get_memory_provenance(
    memory_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.intelligence_service.get_memory_provenance(
            user_id=current_user["user_id"],
            memory_id=memory_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.delete("/memories/{memory_id}")
def delete_memory(
    memory_id: str,
    mode: Literal["standard", "privacy"] = Query(default="standard"),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        res = container.intelligence_service.delete_memory(
            user_id=current_user["user_id"],
            memory_id=memory_id,
            mode=mode,
        )
        return {"deleted": True, "memory_id": memory_id, "mode": mode, "details": res if isinstance(res, dict) else {}}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/context-graph")
def list_context_edges(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "edges": container.intelligence_service.list_context_edges(
            current_user["user_id"], tenant_id=current_user.get("tenant_id", "")
        )
    }


@router.post("/context-graph", status_code=status.HTTP_201_CREATED)
def add_context_edge(
    payload: CreateContextEdgeRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return container.intelligence_service.add_context_edge(
        user_id=current_user["user_id"],
        subject_type=payload.subject_type,
        subject_name=payload.subject_name,
        predicate=payload.predicate,
        object_type=payload.object_type,
        object_name=payload.object_name,
        provenance_type=payload.provenance_type,
        provenance_id=payload.provenance_id,
        tenant_id=current_user.get("tenant_id", ""),
        access_scope=payload.access_scope,
    )


@router.post("/permissions", status_code=status.HTTP_201_CREATED)
def grant_memory_permission(
    payload: SharePermissionRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.intelligence_service.grant_memory_permission(
            owner_id=current_user["user_id"],
            memory_id=payload.memory_id,
            principal_id=payload.principal_id,
            permission=payload.permission,
            tenant_id=current_user.get("tenant_id", ""),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.delete("/permissions")
def revoke_memory_permission(
    memory_id: str = Query(...),
    principal_id: str = Query(...),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    revoked = container.intelligence_service.revoke_memory_permission(
        owner_id=current_user["user_id"],
        memory_id=memory_id,
        principal_id=principal_id,
    )
    return {"revoked": revoked, "memory_id": memory_id, "principal_id": principal_id}


@router.get("/workflows")
def list_workflows(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "workflows": container.intelligence_service.list_workflows(
            current_user["user_id"], tenant_id=current_user.get("tenant_id", "")
        )
    }


@router.post("/workflows/{workflow_id}/approve")
def approve_workflow(
    workflow_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.intelligence_service.approve_workflow(
            user_id=current_user["user_id"],
            workflow_id=workflow_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/workflows/{workflow_id}/reject")
def reject_workflow(
    workflow_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.intelligence_service.reject_workflow(
            user_id=current_user["user_id"],
            workflow_id=workflow_id,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/workflows/{workflow_id}/tasks")
def list_workflow_tasks(
    workflow_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return {
            "tasks": container.intelligence_service.list_workflow_tasks(
                user_id=current_user["user_id"],
                workflow_id=workflow_id,
            )
        }
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/workflows/tasks/{task_id}/approve")
def approve_workflow_task(
    task_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.intelligence_service.approve_workflow_task(
            user_id=current_user["user_id"],
            task_id=task_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/workflows/tasks/{task_id}/status")
def update_workflow_task_status(
    task_id: str,
    payload: UpdateTaskStatusRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.intelligence_service.update_workflow_task_status(
            user_id=current_user["user_id"],
            task_id=task_id,
            status=payload.status,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get("/lineage")
def list_lineage(
    source_id: str | None = Query(default=None),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "lineage": container.intelligence_service.list_lineage(
            user_id=current_user["user_id"],
            source_id=source_id,
            tenant_id=current_user.get("tenant_id", ""),
        )
    }
