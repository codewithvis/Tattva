"""
Document & Background Job routes for `/api/v1/documents`.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status

from src.api.deps import AppContainer, get_container, get_current_user

router = APIRouter(prefix="/api/v1/documents", tags=["Documents"])


@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    scope: Literal["private", "public"] = Query(default="private"),
    async_mode: bool = Query(default=False),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    raw_bytes = await file.read()
    try:
        return container.document_service.upload_and_ingest(
            user_id=current_user["user_id"],
            filename=file.filename or "document.pdf",
            raw_bytes=raw_bytes,
            tenant_id=current_user.get("tenant_id", ""),
            scope=scope,
            is_admin=current_user.get("role") == "admin",
            run_async=async_mode,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        code = (
            status.HTTP_413_CONTENT_TOO_LARGE
            if "exceeds maximum" in str(exc).lower()
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


@router.get("")
def list_documents(
    include_public: bool = Query(default=True),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    docs = container.document_service.list_documents(
        user_id=current_user["user_id"],
        include_public=include_public,
        tenant_id=current_user.get("tenant_id", ""),
    )
    return {"documents": docs}


@router.get("/jobs")
def list_jobs(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "jobs": container.document_service.list_jobs(
            user_id=current_user["user_id"],
            status=status_filter,
            limit=limit,
            tenant_id=current_user.get("tenant_id", ""),
        )
    }


@router.get("/jobs/{job_id}")
def get_job(
    job_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.document_service.get_job(
            user_id=current_user["user_id"],
            job_id=job_id,
            tenant_id=current_user.get("tenant_id", ""),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/{doc_id}")
def get_document(
    doc_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.document_service.get_document(
            user_id=current_user["user_id"],
            doc_id=doc_id,
            tenant_id=current_user.get("tenant_id", ""),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/{doc_id}/analysis")
def get_document_analysis(
    doc_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.document_service.get_document_analysis(
            user_id=current_user["user_id"],
            doc_id=doc_id,
            tenant_id=current_user.get("tenant_id", ""),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.delete("/{doc_id}")
def delete_document(
    doc_id: str,
    mode: Literal["standard", "privacy"] = Query(default="standard"),
    async_mode: bool = Query(default=False),
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.document_service.delete_document(
            user_id=current_user["user_id"],
            doc_id=doc_id,
            mode=mode,
            run_async=async_mode,
            tenant_id=current_user.get("tenant_id", ""),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
