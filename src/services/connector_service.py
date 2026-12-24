"""
Connector Account Management, Soft Revocation, and Inbound Signed Receipt
Verification Service for TATTVA (Phase 10 + 10.1 + 11).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from src.audit import sanitize_audit_json
from src.connectors.crypto import CryptoConfigError, decrypt_secret, encrypt_secret, rotate_encrypted_secret
from src.connectors.ssrf import validate_https_destination
from src.connectors.webhook import WebhookConnector, verify_webhook_signature
from src.database import ConversationDatabase

MAX_RECEIPT_BODY_BYTES = 64 * 1024  # 64 KB
RECEIPT_MAX_SKEW_SECONDS = 300
_RECEIPT_SIG_RE = re.compile(r"^v1=[0-9a-f]{64}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_connector(row: Any) -> dict[str, Any]:
    d = dict(row)
    d.pop("encrypted_secret", None)
    has_receipt = bool(d.pop("encrypted_receipt_secret", ""))
    d.pop("previous_encrypted_receipt_secret", None)
    d["receipt_secret_provisioned"] = has_receipt
    try:
        d["scopes"] = json.loads(d.pop("scopes_json", "[]") or "[]")
    except Exception:
        d["scopes"] = []
    return d


class ConnectorService:
    """Manages isolated external connector accounts, revocation, dispatches, and signed receipts."""

    def __init__(
        self,
        db: ConversationDatabase,
        resolver: Callable[..., list] | None = None,
        http_post: Callable[..., Any] | None = None,
    ) -> None:
        self.db = db
        self.webhook = WebhookConnector(resolver=resolver, http_post=http_post)

    def _audit(
        self,
        conn: Any,
        user_id: str,
        action: str,
        connector_id: str,
        details: dict[str, Any],
    ) -> None:
        conn.execute(
            """
            INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details_json, created_at)
            VALUES (?, ?, 'connector', ?, ?, ?)
            """,
            (user_id, action, connector_id, sanitize_audit_json(details), _now_iso()),
        )

    def create_webhook_connector(
        self,
        owner_id: str,
        display_name: str,
        endpoint_url: str,
        signing_secret: str,
        tenant_id: str = "",
        key_version: int = 1,
        credential_expires_at: str = "",
        receipt_signing_secret: str = "",
    ) -> dict[str, Any]:
        if not owner_id:
            raise PermissionError("Authentication required")
        clean_name = (display_name or "").strip()
        if not clean_name:
            raise ValueError("Display name is required")
        if not signing_secret or len(signing_secret) < 16:
            raise ValueError("Signing secret must be at least 16 characters")
        if receipt_signing_secret and len(receipt_signing_secret) < 16:
            raise ValueError("Inbound receipt secret must be at least 16 characters")

        normalized_url, _ips = validate_https_destination(endpoint_url, resolver=self.webhook.resolver)
        cid = f"conn-{uuid.uuid4().hex[:12]}"
        enc_secret = encrypt_secret(
            signing_secret,
            key_version=key_version,
            aad_context=f"{owner_id}:{cid}",
        )
        enc_receipt = (
            encrypt_secret(
                receipt_signing_secret,
                key_version=key_version,
                aad_context=f"{owner_id}:{cid}:receipt",
            )
            if receipt_signing_secret
            else ""
        )
        now = _now_iso()

        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT INTO connector_accounts (
                    id, owner_id, tenant_id, connector_type, display_name,
                    endpoint_url, scopes_json, encrypted_secret, key_version,
                    encrypted_receipt_secret, previous_encrypted_receipt_secret,
                    receipt_secret_grace_until, receipt_key_version,
                    status, last_health_at, last_health_error, revoked_at,
                    credential_expires_at, created_at, updated_at
                )
                VALUES (?, ?, ?, 'webhook', ?, ?, ?, ?, ?, ?, '', '', ?, 'connected', ?, '', '', ?, ?, ?)
                """,
                (
                    cid,
                    owner_id,
                    tenant_id or f"tenant-{owner_id}",
                    clean_name,
                    normalized_url,
                    json.dumps(list(self.webhook.required_scopes)),
                    enc_secret,
                    int(key_version),
                    enc_receipt,
                    int(key_version),
                    now,
                    credential_expires_at.strip(),
                    now,
                    now,
                ),
            )
            self._audit(
                conn,
                owner_id,
                "connector_created",
                cid,
                {
                    "connector_type": "webhook",
                    "key_version": key_version,
                    "receipt_secret_provisioned": bool(enc_receipt),
                },
            )
            conn.commit()
        return self.get_connector(connector_id=cid, owner_id=owner_id, tenant_id=tenant_id)

    def list_connectors(self, owner_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        if not owner_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            if tenant_id:
                rows = conn.execute(
                    """
                    SELECT * FROM connector_accounts
                    WHERE owner_id = ? AND (tenant_id = '' OR tenant_id = ?)
                    ORDER BY created_at DESC
                    """,
                    (owner_id, tenant_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM connector_accounts WHERE owner_id = ? ORDER BY created_at DESC",
                    (owner_id,),
                ).fetchall()
        return [_sanitize_connector(r) for r in rows]

    def get_connector(
        self,
        connector_id: str,
        owner_id: str,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        if not owner_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM connector_accounts WHERE id = ?",
                (connector_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Connector {connector_id} not found")
        if row["owner_id"] != owner_id:
            raise PermissionError("Not authorized to access this connector")
        if tenant_id and row["tenant_id"] and row["tenant_id"] != tenant_id:
            raise PermissionError("Not authorized to access this tenant connector")
        return _sanitize_connector(row)

    def check_health(
        self,
        connector_id: str,
        owner_id: str,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        conn_rec = self.get_connector(connector_id=connector_id, owner_id=owner_id, tenant_id=tenant_id)
        if conn_rec["status"] == "revoked":
            return {"connector_id": connector_id, "healthy": False, "error": "Connector has been revoked."}
        now = _now_iso()
        try:
            res = self.webhook.health_check(conn_rec["endpoint_url"])
            with self.db._connect() as db_conn:
                db_conn.execute(
                    """
                    UPDATE connector_accounts
                    SET status = 'connected', last_health_at = ?, last_health_error = '', updated_at = ?
                    WHERE id = ? AND owner_id = ?
                    """,
                    (now, now, connector_id, owner_id),
                )
                self._audit(db_conn, owner_id, "connector_health_check", connector_id, {"healthy": True})
                db_conn.commit()
            return {"connector_id": connector_id, **res}
        except Exception as exc:
            err = str(exc)[:300]
            with self.db._connect() as db_conn:
                db_conn.execute(
                    """
                    UPDATE connector_accounts
                    SET status = 'unhealthy', last_health_at = ?, last_health_error = ?, updated_at = ?
                    WHERE id = ? AND owner_id = ?
                    """,
                    (now, err, now, connector_id, owner_id),
                )
                self._audit(db_conn, owner_id, "connector_health_check", connector_id, {"healthy": False, "error": err})
                db_conn.commit()
            return {"connector_id": connector_id, "healthy": False, "error": err}

    def rotate_key(
        self,
        connector_id: str,
        owner_id: str,
        new_key_version: int,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        rec = self.get_connector(connector_id=connector_id, owner_id=owner_id, tenant_id=tenant_id)
        if rec["status"] == "revoked":
            raise RuntimeError("Cannot rotate key on a revoked connector.")
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT status, encrypted_secret FROM connector_accounts WHERE id = ? AND owner_id = ?",
                (connector_id, owner_id),
            ).fetchone()
            if row is None or row["status"] == "revoked" or not row["encrypted_secret"]:
                conn.rollback()
                raise RuntimeError("Cannot rotate key on a revoked connector.")
            rotated = rotate_encrypted_secret(
                row["encrypted_secret"],
                new_key_version=int(new_key_version),
                aad_context=f"{owner_id}:{connector_id}",
            )
            conn.execute(
                """
                UPDATE connector_accounts
                SET encrypted_secret = ?, key_version = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (rotated, int(new_key_version), _now_iso(), connector_id, owner_id),
            )
            self._audit(conn, owner_id, "connector_key_rotated", connector_id, {"new_key_version": int(new_key_version)})
            conn.commit()
        return self.get_connector(connector_id=connector_id, owner_id=owner_id, tenant_id=tenant_id)

    def rotate_receipt_key(
        self,
        connector_id: str,
        owner_id: str,
        new_receipt_secret: str,
        new_key_version: int = 1,
        grace_hours: int = 24,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        """Provision or rotate the inbound receipt verification secret with an optional grace window."""
        self.get_connector(connector_id=connector_id, owner_id=owner_id, tenant_id=tenant_id)
        if not new_receipt_secret or len(new_receipt_secret) < 16:
            raise ValueError("Inbound receipt secret must be at least 16 characters")

        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        new_enc = encrypt_secret(
            new_receipt_secret,
            key_version=int(new_key_version),
            aad_context=f"{owner_id}:{connector_id}:receipt",
        )
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT status, encrypted_receipt_secret FROM connector_accounts WHERE id = ? AND owner_id = ?",
                (connector_id, owner_id),
            ).fetchone()
            if row is None or row["status"] != "connected":
                conn.rollback()
                raise PermissionError("Cannot rotate receipt key on a revoked connector.")
            prev_enc = row["encrypted_receipt_secret"] or ""
            grace_until = (
                (now_dt + timedelta(hours=int(grace_hours))).isoformat()
                if prev_enc and int(grace_hours) > 0
                else ""
            )
            conn.execute(
                """
                UPDATE connector_accounts
                SET encrypted_receipt_secret = ?,
                    previous_encrypted_receipt_secret = ?,
                    receipt_secret_grace_until = ?,
                    receipt_key_version = ?,
                    updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (new_enc, prev_enc if grace_until else "", grace_until, int(new_key_version), now, connector_id, owner_id),
            )
            self._audit(
                conn,
                owner_id,
                "connector_receipt_key_rotated",
                connector_id,
                {"new_key_version": int(new_key_version), "grace_hours": int(grace_hours)},
            )
            conn.commit()
        return self.get_connector(connector_id=connector_id, owner_id=owner_id, tenant_id=tenant_id)

    def disconnect_connector(
        self,
        connector_id: str,
        owner_id: str,
        tenant_id: str = "",
    ) -> bool:
        """
        Idempotent soft revocation (fail-closed):
        - Marks connector `revoked`, records `revoked_at`, wipes `encrypted_secret`
        - Cancels pending/scheduled actions & pending background jobs for this connector
        """
        rec = self.get_connector(connector_id=connector_id, owner_id=owner_id, tenant_id=tenant_id)
        if rec["status"] == "revoked":
            return True

        now = _now_iso()
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                UPDATE connector_accounts
                SET status = 'revoked',
                    revoked_at = ?,
                    encrypted_secret = '',
                    encrypted_receipt_secret = '',
                    previous_encrypted_receipt_secret = '',
                    receipt_secret_grace_until = '',
                    updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (now, now, connector_id, owner_id),
            )
            # Cancel pending/scheduled actions targeting this connector
            act_rows = conn.execute(
                """
                SELECT id, parameters_json FROM action_requests
                WHERE owner_id = ? AND action_type = 'webhook_dispatch'
                  AND execution_status IN ('not_started', 'scheduled')
                """,
                (owner_id,),
            ).fetchall()
            cancelled_actions = 0
            for ar in act_rows:
                try:
                    params = json.loads(ar["parameters_json"] or "{}")
                except Exception:
                    params = {}
                if params.get("connector_id") == connector_id:
                    conn.execute(
                        """
                        UPDATE action_requests
                        SET approval_status = 'cancelled',
                            execution_status = 'failed',
                            error_message = 'Connector revoked before dispatch.',
                            updated_at = ?
                        WHERE id = ? AND owner_id = ?
                        """,
                        (now, ar["id"], owner_id),
                    )
                    cancelled_actions += 1

            # Block pending/failed background jobs targeting this connector
            job_rows = conn.execute(
                """
                SELECT id, payload_json FROM background_jobs
                WHERE owner_id = ? AND status IN ('pending', 'failed')
                """,
                (owner_id,),
            ).fetchall()
            cancelled_jobs = 0
            for jr in job_rows:
                if connector_id in (jr["payload_json"] or ""):
                    conn.execute(
                        """
                        UPDATE background_jobs
                        SET status = 'failed',
                            error_message = 'Connector revoked before dispatch.',
                            updated_at = ?
                        WHERE id = ? AND owner_id = ?
                        """,
                        (now, jr["id"], owner_id),
                    )
                    cancelled_jobs += 1

            self._audit(
                conn,
                owner_id,
                "connector_revoked",
                connector_id,
                {"cancelled_actions": cancelled_actions, "cancelled_jobs": cancelled_jobs},
            )
            conn.commit()
        return True

    revoke_connector = disconnect_connector

    def dispatch_webhook(
        self,
        connector_id: str,
        owner_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
        tenant_id: str = "",
    ) -> dict[str, Any]:
        self.get_connector(connector_id=connector_id, owner_id=owner_id, tenant_id=tenant_id)
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT endpoint_url, encrypted_secret, status FROM connector_accounts WHERE id = ? AND owner_id = ?",
                (connector_id, owner_id),
            ).fetchone()
        if row is None or row["status"] != "connected" or not row["encrypted_secret"]:
            with self.db._connect() as conn:
                self._audit(
                    conn,
                    owner_id,
                    "connector_dispatch_blocked",
                    connector_id,
                    {"reason": f"status={row['status'] if row else 'missing'}"},
                )
                conn.commit()
            raise RuntimeError(f"Connector {connector_id} is revoked or unavailable (fail-closed).")

        secret = decrypt_secret(
            row["encrypted_secret"],
            aad_context=f"{owner_id}:{connector_id}",
        )
        res = self.webhook.execute(
            endpoint_url=row["endpoint_url"],
            secret=secret,
            payload=payload,
            idempotency_key=idempotency_key,
        )
        with self.db._connect() as conn:
            event_name = "connector_dispatch_failed" if res.state == "failed" else "connector_dispatch"
            self._audit(
                conn,
                owner_id,
                event_name,
                connector_id,
                {"external_ref": res.external_ref, "state": res.state, "http_status": res.http_status},
            )
            conn.commit()
        return {
            "external_ref": res.external_ref,
            "state": res.state,
            "http_status": res.http_status,
            "message": res.message,
            "evidence": res.evidence,
        }

    def verify_and_record_receipt(
        self,
        connector_id: str,
        raw_body: bytes,
        timestamp_header: str,
        signature_header: str,
    ) -> dict[str, Any]:
        """
        Verify an inbound HMAC-SHA256 signed delivery receipt and atomically update
        the matching `action_requests` row and `audit_logs`.
        """
        if not raw_body:
            raise ValueError("Receipt payload is empty.")
        if len(raw_body) > MAX_RECEIPT_BODY_BYTES:
            raise ValueError("Receipt payload exceeds maximum allowed size.")
        if not timestamp_header or not signature_header:
            raise PermissionError("Missing receipt signature or timestamp headers.")
        try:
            ts = int(str(timestamp_header).strip())
        except ValueError as exc:
            raise ValueError("Invalid X-TATTVA-Timestamp header.") from exc

        sig_clean = str(signature_header).strip()
        if not _RECEIPT_SIG_RE.match(sig_clean):
            raise PermissionError("Malformed receipt signature format.")

        # Reject stale/replayed timestamps BEFORE querying or decrypting connector secrets (PBKDF2 CPU DoS defense).
        if abs(int(time.time()) - ts) > RECEIPT_MAX_SKEW_SECONDS:
            raise PermissionError("Expired receipt timestamp.")

        with self.db._connect() as conn:
            conn_row = conn.execute(
                """
                SELECT id, owner_id, tenant_id, status,
                       encrypted_receipt_secret, previous_encrypted_receipt_secret,
                       receipt_secret_grace_until
                FROM connector_accounts
                WHERE id = ?
                """,
                (connector_id,),
            ).fetchone()
        if conn_row is None:
            raise LookupError(f"Connector {connector_id} not found")
        if conn_row["status"] != "connected":
            raise PermissionError("Connector is revoked or disconnected.")
        if not conn_row["encrypted_receipt_secret"]:
            raise PermissionError("Inbound receipt verification secret is not provisioned for this connector.")

        owner_id = conn_row["owner_id"]
        tenant_id = conn_row["tenant_id"]
        aad = f"{owner_id}:{connector_id}:receipt"
        verified = False
        try:
            primary_secret = decrypt_secret(conn_row["encrypted_receipt_secret"], aad_context=aad)
            verified = verify_webhook_signature(
                secret=primary_secret,
                timestamp=ts,
                raw_body=raw_body,
                signature_header=signature_header,
            )
        except (CryptoConfigError, ValueError) as exc:
            raise PermissionError("Connector credential verification unavailable.") from exc

        if not verified and conn_row["previous_encrypted_receipt_secret"] and conn_row["receipt_secret_grace_until"]:
            try:
                grace_dt = datetime.fromisoformat(conn_row["receipt_secret_grace_until"])
                if grace_dt > datetime.now(timezone.utc):
                    prev_secret = decrypt_secret(conn_row["previous_encrypted_receipt_secret"], aad_context=aad)
                    verified = verify_webhook_signature(
                        secret=prev_secret,
                        timestamp=ts,
                        raw_body=raw_body,
                        signature_header=signature_header,
                    )
            except (CryptoConfigError, ValueError):
                verified = False

        if not verified:
            raise PermissionError("Invalid or expired receipt signature.")

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            raise ValueError("Malformed JSON receipt payload.") from exc

        event_id = str(payload.get("event_id") or "").strip()
        external_ref = str(payload.get("delivery_id") or payload.get("external_ref") or "").strip()
        outcome = str(payload.get("outcome") or "").strip()
        if not event_id or not external_ref or outcome not in ("verified_delivered", "failed"):
            raise ValueError("Receipt must include event_id, delivery_id/external_ref, and outcome ('verified_delivered' or 'failed').")

        payload_hash = hashlib.sha256(raw_body).hexdigest()
        now = _now_iso()

        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            existing_rec = conn.execute(
                "SELECT id, action_id, outcome FROM webhook_receipts WHERE connector_id = ? AND event_id = ?",
                (connector_id, event_id),
            ).fetchone()
            if existing_rec is not None:
                act_row = conn.execute(
                    "SELECT execution_status FROM action_requests WHERE id = ?",
                    (existing_rec["action_id"],),
                ).fetchone()
                conn.commit()
                return {
                    "accepted": True,
                    "duplicate": True,
                    "receipt_id": existing_rec["id"],
                    "action_id": existing_rec["action_id"],
                    "execution_status": act_row["execution_status"] if act_row else existing_rec["outcome"],
                }

            # Locate matching action owned by connector's verified owner/tenant
            candidates = conn.execute(
                """
                SELECT id, parameters_json, result_json, execution_status
                FROM action_requests
                WHERE owner_id = ? AND tenant_id = ? AND action_type = 'webhook_dispatch'
                ORDER BY created_at DESC
                """,
                (owner_id, tenant_id),
            ).fetchall()

            matched_act = None
            for ar in candidates:
                try:
                    p = json.loads(ar["parameters_json"] or "{}")
                    r = json.loads(ar["result_json"] or "{}")
                except Exception:
                    continue
                if p.get("connector_id") == connector_id and r.get("external_ref") == external_ref:
                    matched_act = (ar, r)
                    break

            if matched_act is None:
                conn.rollback()
                raise LookupError("No matching dispatch found for connector and delivery reference.")

            ar, res_dict = matched_act
            action_id = ar["id"]
            cur_status = ar["execution_status"]

            if cur_status in ("submitted", "uncertain"):
                new_status = outcome
            elif cur_status == outcome:
                new_status = cur_status
            else:
                # Contradictory or out-of-order receipt: never silently overwrite prior evidence!
                new_status = "conflicted"

            receipt_id = f"rcpt-{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO webhook_receipts (
                    id, connector_id, action_id, owner_id, tenant_id,
                    external_ref, event_id, outcome, payload_hash, received_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (receipt_id, connector_id, action_id, owner_id, tenant_id, external_ref, event_id, outcome, payload_hash, now),
            )

            receipts_list = list(res_dict.get("receipts") or [])
            receipts_list.append(
                {
                    "receipt_id": receipt_id,
                    "event_id": event_id,
                    "outcome": outcome,
                    "payload_hash": payload_hash,
                    "received_at": now,
                    "evidence_kind": "cryptographic_signed_claim",
                }
            )
            res_dict["receipts"] = receipts_list

            err_msg = (
                "Contradictory delivery receipts received; manual investigation required."
                if new_status == "conflicted"
                else ("" if new_status == "verified_delivered" else f"Receipt reported outcome: {outcome}")
            )

            conn.execute(
                """
                UPDATE action_requests
                SET execution_status = ?, result_json = ?, error_message = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (new_status, json.dumps(res_dict, ensure_ascii=False), err_msg, now, action_id, owner_id),
            )

            conn.execute(
                """
                INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details_json, created_at)
                VALUES (?, ?, 'action_request', ?, ?, ?)
                """,
                (
                    owner_id,
                    f"receipt_{new_status}",
                    action_id,
                    json.dumps(
                        {
                            "receipt_id": receipt_id,
                            "connector_id": connector_id,
                            "event_id": event_id,
                            "external_ref": external_ref,
                            "outcome": outcome,
                            "resulting_status": new_status,
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
            conn.commit()

        return {
            "accepted": True,
            "duplicate": False,
            "receipt_id": receipt_id,
            "action_id": action_id,
            "execution_status": new_status,
        }
