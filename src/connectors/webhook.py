"""
Secure Outbound Webhook Connector for TATTVA (Phase 10 + 10.1).

Enforces:
- Strict HTTPS + SSRF + DNS-rebinding validation (`validate_https_destination`)
- IP-pinned HTTP requests (`build_pinned_request_target`) so `httpx` cannot re-resolve DNS
- Redirects disabled (`follow_redirects=False`) and `3xx` rejected
- Bounded connect/read timeouts and response-size cap (`MAX_WEBHOOK_RESPONSE_BYTES`)
- Timestamped HMAC-SHA256 signatures (`X-TATTVA-Timestamp`, `X-TATTVA-Signature`)
- Honest `submitted` vs `verified_delivered` vs `uncertain` vs `failed` semantics
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from typing import Any, Callable

import httpx

from src.connectors.base import BaseConnector, ConnectorResult
from src.connectors.ssrf import build_pinned_request_target, validate_https_destination

MAX_WEBHOOK_RESPONSE_BYTES = 64 * 1024  # 64 KB


def sign_webhook_payload(secret: str, timestamp: int, raw_body: bytes) -> str:
    msg = f"{timestamp}.".encode("utf-8") + raw_body
    digest = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"v1={digest}"


def verify_webhook_signature(
    secret: str,
    timestamp: int,
    raw_body: bytes,
    signature_header: str,
    max_skew_seconds: int = 300,
    now_ts: int | None = None,
) -> bool:
    """Verify HMAC-SHA256 signature and reject replayed/expired timestamps."""
    current = int(now_ts if now_ts is not None else time.time())
    if abs(current - int(timestamp)) > max_skew_seconds:
        return False
    expected = sign_webhook_payload(secret=secret, timestamp=int(timestamp), raw_body=raw_body)
    return hmac.compare_digest(expected, (signature_header or "").strip())


class WebhookConnector(BaseConnector):
    connector_type = "webhook"
    required_scopes = ("webhook:dispatch",)

    def __init__(
        self,
        timeout_seconds: float = 10.0,
        resolver: Callable[..., list] | None = None,
        http_post: Callable[..., Any] | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.resolver = resolver
        self.http_post = http_post

    def health_check(self, endpoint_url: str) -> dict[str, Any]:
        normalized, ips = validate_https_destination(endpoint_url, resolver=self.resolver)
        return {
            "healthy": True,
            "endpoint_url": normalized,
            "validated_ip_count": len(ips),
        }

    def execute(
        self,
        endpoint_url: str,
        secret: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ConnectorResult:
        normalized, ips = validate_https_destination(endpoint_url, resolver=self.resolver)
        pinned_url, host_header, sni_host = build_pinned_request_target(normalized, ips)
        ts = int(time.time())
        raw_body = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        sig = sign_webhook_payload(secret=secret, timestamp=ts, raw_body=raw_body)
        external_ref = f"wh-{uuid.uuid4().hex[:12]}"

        headers = {
            "Content-Type": "application/json",
            "Host": host_header,
            "Idempotency-Key": idempotency_key,
            "X-TATTVA-Timestamp": str(ts),
            "X-TATTVA-Signature": sig,
            "X-TATTVA-Delivery-ID": external_ref,
        }

        timeout = httpx.Timeout(
            connect=min(5.0, self.timeout_seconds),
            read=self.timeout_seconds,
            write=min(5.0, self.timeout_seconds),
            pool=min(5.0, self.timeout_seconds),
        )

        try:
            if self.http_post is not None:
                resp = self.http_post(
                    pinned_url,
                    content=raw_body,
                    headers=headers,
                    timeout=timeout,
                    sni_hostname=sni_host,
                )
            else:
                with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                    req = client.build_request(
                        "POST",
                        pinned_url,
                        content=raw_body,
                        headers=headers,
                        extensions={"sni_hostname": sni_host},
                    )
                    resp = client.send(req)
        except httpx.TimeoutException as exc:
            return ConnectorResult(
                external_ref=external_ref,
                state="uncertain",
                message=f"Webhook request timed out; delivery outcome uncertain ({exc.__class__.__name__}).",
            )
        except Exception as exc:
            return ConnectorResult(
                external_ref=external_ref,
                state="uncertain",
                message=f"Webhook transport error; delivery outcome uncertain ({exc.__class__.__name__}).",
            )

        content_bytes = getattr(resp, "content", b"") or b""
        if len(content_bytes) > MAX_WEBHOOK_RESPONSE_BYTES:
            return ConnectorResult(
                external_ref=external_ref,
                state="uncertain",
                http_status=int(getattr(resp, "status_code", 0)),
                message="Webhook response exceeded 64 KB limit; outcome marked uncertain.",
            )

        status_code = int(getattr(resp, "status_code", 0))
        if 300 <= status_code < 400:
            return ConnectorResult(
                external_ref=external_ref,
                state="failed",
                http_status=status_code,
                message=f"Webhook redirect (HTTP {status_code}) blocked for SSRF protection.",
            )
        if 200 <= status_code < 300:
            return ConnectorResult(
                external_ref=external_ref,
                state="submitted",
                http_status=status_code,
                message=(
                    f"Webhook accepted by endpoint (HTTP {status_code}); "
                    "downstream delivery is 'submitted' and not yet verified."
                ),
                evidence={
                    "http_status": status_code,
                    "idempotency_key": idempotency_key,
                    "pinned_ip": ips[0],
                    "delivery_verified": False,
                },
            )
        if status_code >= 500 or status_code == 429:
            return ConnectorResult(
                external_ref=external_ref,
                state="uncertain",
                http_status=status_code,
                message=f"Destination returned transient HTTP {status_code}; manual reconciliation recommended.",
            )
        return ConnectorResult(
            external_ref=external_ref,
            state="failed",
            http_status=status_code,
            message=f"Destination rejected webhook with HTTP {status_code}.",
        )

    def verify_state(self, endpoint_url: str, external_ref: str) -> str:
        # Push webhooks have no pull-verification protocol without a signed callback
        return "uncertain"
