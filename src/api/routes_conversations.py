"""
Conversation routes for `/api/v1/conversations`.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from src.api.deps import AppContainer, get_container, get_current_user
from src.api.schemas import ConversationResponse, CreateConversationRequest

router = APIRouter(prefix="/api/v1/conversations", tags=["Conversations"])


@router.post("", response_model=ConversationResponse, status_code=status.HTTP_201_CREATED)
def create_conversation(
    payload: CreateConversationRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return container.conversation_service.create_conversation(
        user_id=current_user["user_id"],
        title=payload.title,
        tenant_id=current_user.get("tenant_id", ""),
    )


@router.get("", response_model=list[ConversationResponse])
def list_conversations(
    limit: int = 50,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> list[dict[str, Any]]:
    return container.conversation_service.list_conversations(
        user_id=current_user["user_id"],
        limit=limit,
        tenant_id=current_user.get("tenant_id", ""),
    )


@router.get("/{conv_id}")
def get_conversation(
    conv_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        conv = container.conversation_service.get_conversation(
            conv_id=conv_id,
            user_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
        messages = container.conversation_service.get_messages(
            conv_id=conv_id,
            user_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
        return {"conversation": conv, "messages": messages}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.delete("/{conv_id}")
def delete_conversation(
    conv_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        container.conversation_service.delete_conversation(
            conv_id=conv_id,
            user_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
        return {"deleted": True, "conversation_id": conv_id}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
