"""
Connector Management routes for `/api/v1/connectors`.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from src.api.deps import AppContainer, get_container, get_current_user, resolve_client_ip
from src.api.schemas import CreateWebhookConnectorRequest, RotateConnectorKeyRequest, RotateReceiptKeyRequest
from src.connectors.ssrf import SSRFError
from src.services.connector_service import MAX_RECEIPT_BODY_BYTES

router = APIRouter(prefix="/api/v1/connectors", tags=["Connectors"])


@router.get("")
def list_connectors(
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return {
        "connectors": container.connector_service.list_connectors(
            owner_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
    }


@router.post("/webhook", status_code=status.HTTP_201_CREATED)
def create_webhook_connector(
    payload: CreateWebhookConnectorRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        conn = container.connector_service.create_webhook_connector(
            owner_id=current_user["user_id"],
            display_name=payload.display_name,
            endpoint_url=payload.endpoint_url,
            signing_secret=payload.signing_secret,
            tenant_id=current_user.get("tenant_id", ""),
            key_version=payload.key_version,
            credential_expires_at=payload.credential_expires_at,
            receipt_signing_secret=payload.receipt_signing_secret,
        )
        return {"connector": conn}
    except (SSRFError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/{connector_id}/health")
def check_connector_health(
    connector_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return container.connector_service.check_health(
            connector_id=connector_id,
            owner_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/{connector_id}/rotate-key")
def rotate_connector_key(
    connector_id: str,
    payload: RotateConnectorKeyRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        conn = container.connector_service.rotate_key(
            connector_id=connector_id,
            owner_id=current_user["user_id"],
            new_key_version=payload.new_key_version,
            tenant_id=current_user.get("tenant_id", ""),
        )
        return {"connector": conn}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/{connector_id}/rotate-receipt-key")
def rotate_receipt_key(
    connector_id: str,
    payload: RotateReceiptKeyRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        conn = container.connector_service.rotate_receipt_key(
            connector_id=connector_id,
            owner_id=current_user["user_id"],
            new_receipt_secret=payload.new_receipt_secret,
            new_key_version=payload.new_key_version,
            grace_hours=payload.grace_hours,
            tenant_id=current_user.get("tenant_id", ""),
        )
        return {"connector": conn}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete("/{connector_id}")
def disconnect_connector(
    connector_id: str,
    current_user: dict[str, Any] = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        ok = container.connector_service.disconnect_connector(
            connector_id=connector_id,
            owner_id=current_user["user_id"],
            tenant_id=current_user.get("tenant_id", ""),
        )
        return {"disconnected": ok, "connector_id": connector_id}
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/{connector_id}/receipts")
async def ingest_signed_receipt(
    connector_id: str,
    request: Request,
    x_tattva_timestamp: str | None = Header(default=None, alias="X-Tattva-Timestamp"),
    x_tattva_signature: str | None = Header(default=None, alias="X-Tattva-Signature"),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    client_ip = resolve_client_ip(request)
    container.receipt_ip_rate_limiter.check(f"receipt_ip:{client_ip}")
    container.receipt_connector_rate_limiter.check(f"receipt_conn:{connector_id}")

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_RECEIPT_BODY_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail="Receipt payload exceeds maximum allowed size.",
                )
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Content-Length header.",
            )

    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > MAX_RECEIPT_BODY_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Receipt payload exceeds maximum allowed size.",
            )
        chunks.append(chunk)
    raw_body = b"".join(chunks)

    try:
        return container.connector_service.verify_and_record_receipt(
            connector_id=connector_id,
            raw_body=raw_body,
            timestamp_header=x_tattva_timestamp,
            signature_header=x_tattva_signature,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
