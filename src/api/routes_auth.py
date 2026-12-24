"""
Authentication routes for `/api/v1/auth`.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from src.api.deps import AppContainer, get_container, get_current_user, resolve_client_ip
from src.api.schemas import (
    AuthTokenResponse,
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    UserResponse,
)
from src.auth import AuthError

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    request: Request,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    client_host = resolve_client_ip(request)
    container.auth_rate_limiter.check(f"register:{client_host}")
    try:
        return container.auth_service.register(
            username=payload.username,
            password=payload.password,
            display_name=payload.display_name,
        )
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/login", response_model=AuthTokenResponse)
def login(
    payload: LoginRequest,
    request: Request,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    client_host = resolve_client_ip(request)
    container.auth_rate_limiter.check(f"login:{client_host}")
    try:
        return container.auth_service.login(
            username=payload.username,
            password=payload.password,
        )
    except AuthError as exc:
        code = status.HTTP_429_TOO_MANY_REQUESTS if "too many" in str(exc).lower() else status.HTTP_401_UNAUTHORIZED
        raise HTTPException(status_code=code, detail=str(exc)) from exc


@router.post("/logout")
def logout(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    revoked = container.auth_service.logout(current_user["_session_token"])
    return {"logged_out": bool(revoked)}


@router.post("/refresh", response_model=AuthTokenResponse)
def refresh_session(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """Rotate the active server-side session token and revoke the previous token."""
    try:
        return container.auth_service.refresh_session(current_user["_session_token"])
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        container.auth_service.change_password(
            raw_token=current_user["_session_token"],
            current_password=payload.current_password,
            new_password=payload.new_password,
        )
        return {"password_changed": True, "sessions_revoked": True}
    except AuthError as exc:
        msg = str(exc)
        code = status.HTTP_400_BAD_REQUEST if "incorrect" in msg.lower() or "at least" in msg.lower() else status.HTTP_401_UNAUTHORIZED
        raise HTTPException(status_code=code, detail=msg) from exc


@router.get("/me", response_model=UserResponse)
def get_me(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {
        "user_id": current_user["user_id"],
        "username": current_user["username"],
        "display_name": current_user["display_name"],
        "role": current_user["role"],
        "tenant_id": current_user["tenant_id"],
    }
