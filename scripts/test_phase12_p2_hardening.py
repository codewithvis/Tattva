"""
Phase 12 P2 Security Hardening Regression Tests:
1. HTTP security headers, TrustedHostMiddleware, HSTS, and production docs toggle
2. Separate inbound receipt verification secret, dual-key rotation grace, and Migration 15 rollback
3. Streaming receipt body-size limit enforcement
4. Centralized audit log secret redaction
"""
from __future__ import annotations

import json
import socket
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config import Config
from src.api.main import create_app
from src.audit import sanitize_audit_details, sanitize_audit_json
from src.connectors.webhook import sign_webhook_payload
from src.migrations import rollback_migration_015, run_migrations


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "p12p2.db") -> TestClient:
    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "VECTOR_BACKEND", "numpy")
    app = create_app(
        db_path=tmp_path / name,
        vector_dir=tmp_path / "vec",
        kg_path=tmp_path / "vec" / "kg.json",
        upload_dir=tmp_path / "uploads",
        enable_scheduler=False,
    )
    return TestClient(app)


def _register_and_login(client: TestClient, username: str, password: str = "StrongPass!123") -> dict:
    assert client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": password, "display_name": username},
    ).status_code == 201
    r_log = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert r_log.status_code == 200
    data = r_log.json()
    return {"headers": {"Authorization": f"Bearer {data['access_token']}"}, "user": data["user"]}


def test_p2_security_headers_trusted_host_hsts_and_docs_toggle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Production requires explicit non-wildcard TATTVA_ALLOWED_HOSTS
    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.setenv("TATTVA_SECRET_KEY", "prod-secret-key-0123456789")
    monkeypatch.delenv("TATTVA_ALLOWED_HOSTS", raising=False)
    with pytest.raises(RuntimeError, match="TATTVA_ALLOWED_HOSTS"):
        _make_app(tmp_path, monkeypatch, "prod_fail1.db")

    monkeypatch.setenv("TATTVA_ALLOWED_HOSTS", "*")
    with pytest.raises(RuntimeError, match="TATTVA_ALLOWED_HOSTS"):
        _make_app(tmp_path, monkeypatch, "prod_fail2.db")

    # 2. Production with explicit allowed hosts, HSTS disabled by default, docs disabled by default
    monkeypatch.setenv("TATTVA_ALLOWED_HOSTS", "api.tattva.local,testserver")
    monkeypatch.delenv("TATTVA_BEHIND_HTTPS", raising=False)
    monkeypatch.delenv("TATTVA_ENABLE_DOCS", raising=False)
    prod_client = _make_app(tmp_path, monkeypatch, "prod_ok.db")

    r_ok = prod_client.get("/api/v1/health", headers={"Host": "api.tattva.local"})
    assert r_ok.status_code == 200
    assert r_ok.headers["X-Content-Type-Options"] == "nosniff"
    assert r_ok.headers["X-Frame-Options"] == "DENY"
    assert r_ok.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "Content-Security-Policy" in r_ok.headers
    assert "Strict-Transport-Security" not in r_ok.headers

    # Security headers also present on error responses
    r_err = prod_client.get("/api/v1/auth/me", headers={"Host": "api.tattva.local"})
    assert r_err.status_code == 401
    assert r_err.headers["X-Content-Type-Options"] == "nosniff"
    assert r_err.headers["X-Frame-Options"] == "DENY"

    # Untrusted Host rejected
    r_bad_host = prod_client.get("/api/v1/health", headers={"Host": "evil.attacker.com"})
    assert r_bad_host.status_code == 400

    # Docs disabled by default in production
    assert prod_client.get("/api/v1/docs", headers={"Host": "api.tattva.local"}).status_code == 404
    assert prod_client.get("/api/v1/redoc", headers={"Host": "api.tattva.local"}).status_code == 404
    assert prod_client.get("/api/v1/openapi.json", headers={"Host": "api.tattva.local"}).status_code == 404

    # 3. HSTS + explicit docs enablement in production
    monkeypatch.setenv("TATTVA_BEHIND_HTTPS", "true")
    monkeypatch.setenv("TATTVA_ENABLE_DOCS", "true")
    prod_https = _make_app(tmp_path, monkeypatch, "prod_https.db")
    r_hsts = prod_https.get("/api/v1/health", headers={"Host": "api.tattva.local"})
    assert "max-age=31536000" in r_hsts.headers["Strict-Transport-Security"]
    assert prod_https.get("/api/v1/docs", headers={"Host": "api.tattva.local"}).status_code == 200
    assert prod_https.get("/api/v1/openapi.json", headers={"Host": "api.tattva.local"}).status_code == 200


def test_p2_separate_inbound_receipt_secret_rotation_grace_and_migration15(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.setenv("TATTVA_SECRET_KEY", "prod-secret-key-0123456789")
    monkeypatch.setenv("TATTVA_ALLOWED_HOSTS", "testserver,127.0.0.1,localhost")

    import src.connectors.webhook as wh_mod

    orig_wh_init = wh_mod.WebhookConnector.__init__

    def _patched_wh_init(self, *args, **kwargs):
        orig_wh_init(self, *args, **kwargs)
        self.resolver = lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        self.http_post = lambda *_a, **_k: type("Resp", (), {"status_code": 202, "content": b'{"ok":true}'})()

    monkeypatch.setattr(wh_mod.WebhookConnector, "__init__", _patched_wh_init)

    client = _make_app(tmp_path, monkeypatch, "p2_receipts.db")
    user = _register_and_login(client, "p2_sep_user")
    outbound_secret = "whsec_outbound_only_secret_1234"
    receipt_secret_1 = "whsec_inbound_receipt_secret_v1"
    receipt_secret_2 = "whsec_inbound_receipt_secret_v2"

    # 1. Connector without receipt_signing_secret rejects inbound receipts (fail-closed)
    r_unprov = client.post(
        "/api/v1/connectors/webhook",
        headers=user["headers"],
        json={
            "display_name": "Unprovisioned Hook",
            "endpoint_url": "https://hooks.example.com/unprov",
            "signing_secret": outbound_secret,
        },
    )
    assert r_unprov.status_code == 201
    assert r_unprov.json()["connector"]["receipt_secret_provisioned"] is False
    cid_unprov = r_unprov.json()["connector"]["id"]

    now_ts = int(time.time())
    body_unprov = b'{"event_id":"e-u1","delivery_id":"wh-1","outcome":"verified_delivered"}'
    sig_out = sign_webhook_payload(outbound_secret, now_ts, body_unprov)
    assert (
        client.post(
            f"/api/v1/connectors/{cid_unprov}/receipts",
            content=body_unprov,
            headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sig_out},
        ).status_code
        == 401
    )

    # 2. Connector with separate inbound receipt secret rejects outbound secret, accepts receipt_secret_1
    r_conn = client.post(
        "/api/v1/connectors/webhook",
        headers=user["headers"],
        json={
            "display_name": "Separated Hook",
            "endpoint_url": "https://hooks.example.com/sep",
            "signing_secret": outbound_secret,
            "receipt_signing_secret": receipt_secret_1,
        },
    )
    assert r_conn.status_code == 201
    assert r_conn.json()["connector"]["receipt_secret_provisioned"] is True
    cid = r_conn.json()["connector"]["id"]

    r_act = client.post(
        "/api/v1/actions",
        headers=user["headers"],
        json={
            "action_type": "webhook_dispatch",
            "title": "Dispatch Separated",
            "parameters": {"connector_id": cid, "payload": {"x": 1}},
        },
    )
    aid = r_act.json()["action"]["id"]
    assert client.post(f"/api/v1/actions/{aid}/approval", headers=user["headers"], json={"decision": "approve"}).status_code == 200
    ext_ref = client.post(f"/api/v1/actions/{aid}/execute", headers=user["headers"], json={}).json()["action"]["result"]["external_ref"]

    # Outbound secret CANNOT forge inbound receipt
    body_1 = json.dumps({"event_id": "evt-sep-1", "delivery_id": ext_ref, "outcome": "verified_delivered"}).encode()
    assert (
        client.post(
            f"/api/v1/connectors/{cid}/receipts",
            content=body_1,
            headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sign_webhook_payload(outbound_secret, now_ts, body_1)},
        ).status_code
        == 401
    )

    # 3. Rotate receipt secret with 24h grace period: old secret still works during grace
    r_rot = client.post(
        f"/api/v1/connectors/{cid}/rotate-receipt-key",
        headers=user["headers"],
        json={"new_receipt_secret": receipt_secret_2, "new_key_version": 1, "grace_hours": 24},
    )
    assert r_rot.status_code == 200

    r_grace_ok = client.post(
        f"/api/v1/connectors/{cid}/receipts",
        content=body_1,
        headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sign_webhook_payload(receipt_secret_1, now_ts, body_1)},
    )
    assert r_grace_ok.status_code == 200
    assert r_grace_ok.json()["execution_status"] == "verified_delivered"

    # 4. Expired grace period rejects old secret, new secret still works
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    with client.app.state.container.db._connect() as conn:
        conn.execute("UPDATE connector_accounts SET receipt_secret_grace_until = ? WHERE id = ?", (past, cid))
        conn.commit()

    body_2 = json.dumps({"event_id": "evt-sep-2", "delivery_id": ext_ref, "outcome": "verified_delivered"}).encode()
    assert (
        client.post(
            f"/api/v1/connectors/{cid}/receipts",
            content=body_2,
            headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sign_webhook_payload(receipt_secret_1, now_ts, body_2)},
        ).status_code
        == 401
    )
    assert (
        client.post(
            f"/api/v1/connectors/{cid}/receipts",
            content=body_2,
            headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sign_webhook_payload(receipt_secret_2, now_ts, body_2)},
        ).status_code
        == 200
    )

    # 5. Revocation invalidates both keys
    assert client.delete(f"/api/v1/connectors/{cid}", headers=user["headers"]).status_code == 200
    assert (
        client.post(
            f"/api/v1/connectors/{cid}/receipts",
            content=body_2,
            headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sign_webhook_payload(receipt_secret_2, now_ts, body_2)},
        ).status_code
        == 401
    )

    # 6. Streaming oversized chunked body without Content-Length returns 413
    def _big_stream():
        for _ in range(10):
            yield b"a" * 8192

    r_stream_big = client.post(
        f"/api/v1/connectors/{cid_unprov}/receipts",
        content=_big_stream(),
        headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": "v1=" + ("a" * 64)},
    )
    assert r_stream_big.status_code == 413

    # 7. Migration 15 rollback and reapplication on populated DB
    conn_m = sqlite3.connect(str(tmp_path / "p2_receipts.db"))
    try:
        assert rollback_migration_015(conn_m) is True
        cols_after = [r[1] for r in conn_m.execute("PRAGMA table_info(connector_accounts);").fetchall()]
        assert "encrypted_receipt_secret" not in cols_after
        reapplied = run_migrations(conn_m)
        assert 15 in reapplied
        cols_re = [r[1] for r in conn_m.execute("PRAGMA table_info(connector_accounts);").fetchall()]
        assert "encrypted_receipt_secret" in cols_re
    finally:
        conn_m.close()


def test_p2_audit_log_secret_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TATTVA_ENV", "test")
    monkeypatch.setenv("TATTVA_ALLOWED_HOSTS", "testserver,127.0.0.1,localhost")

    # Unit test nested dicts, lists, and serialized JSON strings
    dirty = {
        "api_key": "AIzaSySecretKey123456789",
        "nested": {
            "authorization": "Bearer super_secret_bearer_token",
            "signing_secret": "whsec_my_secret_123",
            "safe_id": "act-123",
        },
        "items": [
            '{"password": "MyPassword123", "ok": "keep"}',
            "prefix whsec_inline_secret_999 suffix",
        ],
    }
    clean = sanitize_audit_details(dirty)
    assert clean["api_key"] == "[REDACTED]"
    assert clean["nested"]["authorization"] == "[REDACTED]"
    assert clean["nested"]["signing_secret"] == "[REDACTED]"
    assert clean["nested"]["safe_id"] == "act-123"
    assert '"password": "[REDACTED]"' in clean["items"][0]
    assert "whsec_inline_secret_999" not in clean["items"][1]

    # DB persistence check via ActionEngine._audit
    client = _make_app(tmp_path, monkeypatch, "p2_audit.db")
    user = _register_and_login(client, "p2_audit_user")
    uid = user["user"]["user_id"]
    client.app.state.container.action_service.engine._audit(
        uid,
        "test_redaction",
        "act-test",
        {"token": "raw_tok_123", "note": "Bearer abcdefghij123456", "status": "ok"},
        correlation_id="corr-p2-audit",
    )
    logs = client.get("/api/v1/audit?correlation_id=corr-p2-audit", headers=user["headers"]).json()["audit_logs"]
    assert len(logs) == 1
    persisted = logs[0]["details_json"]
    assert "raw_tok_123" not in persisted
    assert "abcdefghij123456" not in persisted
    assert '"status": "ok"' in persisted
    assert sanitize_audit_json(object()) != ""
