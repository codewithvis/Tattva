"""
Phase 12 P0 & P1 Security Remediation Regression Tests:
- P0-1: Fail-closed encryption key enforcement
- P0-2: Inbound webhook receipt rate limiting, body cap, and pre-decryption validation
- P1-3: SQLite WAL mode, busy_timeout, and concurrent writes
- P1-4: Auth rate-limit hardening and trusted-proxy IP resolution
- P1-5: Consistent tenant_id filtering on list & audit queries
"""
from __future__ import annotations

import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config import Config
from src.api.deps import resolve_client_ip
from src.api.main import create_app
from src.connectors.crypto import (
    CryptoConfigError,
    decrypt_secret,
    encrypt_secret,
    rotate_encrypted_secret,
)
from src.connectors.webhook import sign_webhook_payload
from src.database import ConversationDatabase


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "VECTOR_BACKEND", "numpy")
    app = create_app(
        db_path=tmp_path / "p12.db",
        vector_dir=tmp_path / "vec",
        kg_path=tmp_path / "vec" / "kg.json",
        upload_dir=tmp_path / "uploads",
        enable_scheduler=False,
    )
    return TestClient(app)


def _register_and_login(client: TestClient, username: str, password: str = "StrongPass!123") -> dict:
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": password, "display_name": username},
    )
    assert r_reg.status_code == 201, r_reg.text
    r_log = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert r_log.status_code == 200, r_log.text
    data = r_log.json()
    return {
        "headers": {"Authorization": f"Bearer {data['access_token']}"},
        "user": data["user"],
    }


def test_p0_fail_closed_crypto_key_enforcement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TATTVA_SECRET_KEY", raising=False)
    monkeypatch.delenv("TATTVA_CONNECTOR_KEY_V1", raising=False)
    monkeypatch.delenv("TATTVA_CONNECTOR_KEY_V2", raising=False)

    # Unset, empty, staging, prod, misspelled, or production MUST fail closed
    for env_val in (None, "", "staging", "prod", "production", "dev", "local"):
        if env_val is None:
            monkeypatch.delenv("TATTVA_ENV", raising=False)
        else:
            monkeypatch.setenv("TATTVA_ENV", env_val)
        with pytest.raises(CryptoConfigError):
            encrypt_secret("whsec_super_secret_123456")

    # Explicitly permitted development and test modes allow fallback
    for allowed in ("development", "test", "DEVELOPMENT", "Test"):
        monkeypatch.setenv("TATTVA_ENV", allowed)
        ct = encrypt_secret("whsec_super_secret_123456", aad_context="u1:c1")
        assert decrypt_secret(ct, aad_context="u1:c1") == "whsec_super_secret_123456"

    # Production with configured key works + key rotation + AAD tamper fails
    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.setenv("TATTVA_CONNECTOR_KEY_V1", "prod-master-key-v1-strong")
    monkeypatch.setenv("TATTVA_CONNECTOR_KEY_V2", "prod-master-key-v2-strong")
    ct1 = encrypt_secret("whsec_prod_secret_987", key_version=1, aad_context="u1:c1")
    assert decrypt_secret(ct1, aad_context="u1:c1") == "whsec_prod_secret_987"
    ct2 = rotate_encrypted_secret(ct1, new_key_version=2, aad_context="u1:c1")
    assert decrypt_secret(ct2, aad_context="u1:c1") == "whsec_prod_secret_987"
    with pytest.raises(ValueError):
        decrypt_secret(ct2, aad_context="u2:c1")


def test_p0_inbound_receipt_rate_limit_size_and_pre_decryption_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.setenv("TATTVA_SECRET_KEY", "prod-test-secret-key-0123456789")
    monkeypatch.setenv("TATTVA_ALLOWED_HOSTS", "testserver,127.0.0.1,localhost")
    monkeypatch.setenv("TATTVA_RECEIPT_IP_RATE_LIMIT", "12")
    monkeypatch.setenv("TATTVA_RECEIPT_CONNECTOR_RATE_LIMIT", "8")

    import src.connectors.webhook as wh_mod

    orig_wh_init = wh_mod.WebhookConnector.__init__

    def _patched_wh_init(self, *args, **kwargs):
        orig_wh_init(self, *args, **kwargs)
        self.resolver = lambda *_a, **_k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        self.http_post = lambda *_a, **_k: type("Resp", (), {"status_code": 202, "content": b'{"queued":true}'})()

    monkeypatch.setattr(wh_mod.WebhookConnector, "__init__", _patched_wh_init)

    client = _make_app(tmp_path, monkeypatch)

    user = _register_and_login(client, "p12_receipt_user")
    secret = "whsec_p12_receipt_secret_123456"
    r_conn = client.post(
        "/api/v1/connectors/webhook",
        headers=user["headers"],
        json={
            "display_name": "P12 Hook",
            "endpoint_url": "https://hooks.example.com/p12",
            "signing_secret": secret,
            "receipt_signing_secret": secret,
        },
    )
    assert r_conn.status_code == 201, r_conn.text
    cid = r_conn.json()["connector"]["id"]

    # Spy on decrypt_secret inside connector_service to verify invalid requests never trigger PBKDF2
    import src.services.connector_service as cs_mod

    decrypt_calls = {"count": 0}
    real_decrypt = cs_mod.decrypt_secret

    def _spy_decrypt(*args, **kwargs):
        decrypt_calls["count"] += 1
        return real_decrypt(*args, **kwargs)

    monkeypatch.setattr(cs_mod, "decrypt_secret", _spy_decrypt)

    # 1. Missing headers -> 401 without decrypting
    r_missing = client.post(f"/api/v1/connectors/{cid}/receipts", content=b"{}")
    assert r_missing.status_code == 401
    assert decrypt_calls["count"] == 0

    # 2. Malformed signature format -> 401 without decrypting
    now_ts = int(time.time())
    r_bad_fmt = client.post(
        f"/api/v1/connectors/{cid}/receipts",
        content=b'{"event_id":"e1","delivery_id":"wh-1","outcome":"verified_delivered"}',
        headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": "not-v1-hex"},
    )
    assert r_bad_fmt.status_code == 401
    assert decrypt_calls["count"] == 0

    # 3. Stale timestamp -> 401 without decrypting
    stale_ts = now_ts - 600
    stale_body = b'{"event_id":"e2","delivery_id":"wh-1","outcome":"verified_delivered"}'
    stale_sig = sign_webhook_payload(secret, stale_ts, stale_body)
    r_stale = client.post(
        f"/api/v1/connectors/{cid}/receipts",
        content=stale_body,
        headers={"X-TATTVA-Timestamp": str(stale_ts), "X-TATTVA-Signature": stale_sig},
    )
    assert r_stale.status_code == 401
    assert decrypt_calls["count"] == 0

    # 4. Oversized payload (> 64 KB) -> 413 without decrypting
    big_body = b"{" + b'"x":"' + (b"a" * (70 * 1024)) + b'"}'
    r_big = client.post(
        f"/api/v1/connectors/{cid}/receipts",
        content=big_body,
        headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": stale_sig},
    )
    assert r_big.status_code == 413
    assert decrypt_calls["count"] == 0

    # 5. Propose, approve, and execute a webhook action, then deliver 1 valid signed receipt
    r_act = client.post(
        "/api/v1/actions",
        headers=user["headers"],
        json={
            "action_type": "webhook_dispatch",
            "title": "P12 Dispatch",
            "parameters": {"connector_id": cid, "payload": {"k": "v"}},
        },
    )
    assert r_act.status_code == 201
    aid = r_act.json()["action"]["id"]
    assert client.post(f"/api/v1/actions/{aid}/approval", headers=user["headers"], json={"decision": "approve"}).status_code == 200
    r_exec = client.post(f"/api/v1/actions/{aid}/execute", headers=user["headers"], json={})
    assert r_exec.status_code == 200
    ext_ref = r_exec.json()["action"]["result"]["external_ref"]

    valid_body = (
        f'{{"event_id":"evt-p12-1","delivery_id":"{ext_ref}","outcome":"verified_delivered"}}'
    ).encode("utf-8")
    valid_sig = sign_webhook_payload(secret, now_ts, valid_body)
    r_ok = client.post(
        f"/api/v1/connectors/{cid}/receipts",
        content=valid_body,
        headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": valid_sig},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["execution_status"] == "verified_delivered"

    # 6. Burst beyond per-connector limit (8) returns 429
    statuses = [
        client.post(f"/api/v1/connectors/{cid}/receipts", content=b"{}").status_code
        for _ in range(10)
    ]
    assert 429 in statuses


def test_p1_sqlite_wal_busy_timeout_and_concurrent_writes(tmp_path: Path) -> None:
    db = ConversationDatabase(tmp_path / "wal_test.db")
    with db._connect() as conn:
        jm = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        bt = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert str(jm).lower() == "wal"
        assert int(bt) == 5000
        assert int(fk) == 1

    # Rollback safety check
    db.create_conversation(title="KeepMe", user_id="u1")
    with pytest.raises(RuntimeError):
        with db._connect() as conn:
            conn.execute(
                "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES ('c-rb', 'u1', 'RollbackMe', '2026-01-01', '2026-01-01')"
            )
            raise RuntimeError("abort")
    convs = db.list_conversations(user_id="u1")
    assert len(convs) == 1 and convs[0]["title"] == "KeepMe"

    # Concurrent reads and writes across threads
    def _write_conv(idx: int) -> str:
        return db.create_conversation(title=f"Concurrent-{idx}", user_id="u1")

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = list(pool.map(_write_conv, range(12)))
    assert len(ids) == 12
    assert len(db.list_conversations(limit=50, user_id="u1")) == 13


def test_p1_auth_rate_limits_and_trusted_proxy_ip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TATTVA_ENV", "test")
    monkeypatch.setenv("TATTVA_AUTH_RATE_LIMIT", "3")
    monkeypatch.setenv("TATTVA_AUTH_RATE_WINDOW_SECONDS", "60")
    monkeypatch.delenv("TATTVA_TRUSTED_PROXIES", raising=False)

    client = _make_app(tmp_path, monkeypatch)

    # Spoofed X-Forwarded-For must be ignored when TATTVA_TRUSTED_PROXIES is unset
    statuses = []
    for i in range(4):
        r = client.post(
            "/api/v1/auth/login",
            json={"username": f"nouser_{i}", "password": "wrongpassword"},
            headers={"X-Forwarded-For": f"203.0.113.{i + 1}"},
        )
        statuses.append(r.status_code)
    assert statuses[-1] == 429

    # Registration has an independent bucket from login
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"username": "fresh_reg_user", "password": "StrongPass!123"},
    )
    assert r_reg.status_code == 201

    # Direct unit verification of resolve_client_ip with trusted proxy
    class _FakeReq:
        def __init__(self, host: str, xff: str = "") -> None:
            self.client = type("C", (), {"host": host})()
            self.headers = {"X-Forwarded-For": xff} if xff else {}

    monkeypatch.setenv("TATTVA_TRUSTED_PROXIES", "10.0.0.1")
    assert resolve_client_ip(_FakeReq("10.0.0.1", "198.51.100.7")) == "198.51.100.7"
    assert resolve_client_ip(_FakeReq("192.0.2.99", "198.51.100.7")) == "192.0.2.99"


def test_p1_consistent_tenant_isolation_on_lists_and_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TATTVA_ENV", "test")
    client = _make_app(tmp_path, monkeypatch)
    container = client.app.state.container

    u1 = _register_and_login(client, "tenant_iso_u1")
    u2 = _register_and_login(client, "tenant_iso_u2")
    u1_id = u1["user"]["user_id"]

    # Create records for u1 under tenant-a and tenant-b to verify tenant_id filter works even for same user_id
    c_a = container.conversation_service.create_conversation(user_id=u1_id, title="Conv A", tenant_id="tenant-a")
    c_b = container.conversation_service.create_conversation(user_id=u1_id, title="Conv B", tenant_id="tenant-b")
    assert c_a["id"] != c_b["id"]

    convs_a = container.conversation_service.list_conversations(user_id=u1_id, tenant_id="tenant-a")
    assert [c["title"] for c in convs_a] == ["Conv A"]

    with container.db._connect() as conn:
        conn.execute(
            """
            INSERT INTO documents (id, owner_id, tenant_id, scope, source_type, document_name, file_name, file_hash, created_at)
            VALUES ('doc-ta', ?, 'tenant-a', 'private', 'user_uploaded', 'DocA.pdf', 'DocA.pdf', 'ha', '2026-01-01'),
                   ('doc-tb', ?, 'tenant-b', 'private', 'user_uploaded', 'DocB.pdf', 'DocB.pdf', 'hb', '2026-01-01')
            """,
            (u1_id, u1_id),
        )
        conn.execute(
            """
            INSERT INTO situations (id, user_id, tenant_id, title, intent, status, created_at, updated_at)
            VALUES ('sit-ta', ?, 'tenant-a', 'Sit A', 'general', 'active', '2026-01-01', '2026-01-01'),
                   ('sit-tb', ?, 'tenant-b', 'Sit B', 'general', 'active', '2026-01-01', '2026-01-01')
            """,
            (u1_id, u1_id),
        )
        conn.execute(
            """
            INSERT INTO workflows (id, user_id, tenant_id, title, status, created_at, updated_at)
            VALUES ('wf-ta', ?, 'tenant-a', 'WF A', 'pending', '2026-01-01', '2026-01-01'),
                   ('wf-tb', ?, 'tenant-b', 'WF B', 'pending', '2026-01-01', '2026-01-01')
            """,
            (u1_id, u1_id),
        )
        conn.commit()

    docs_a = container.document_service.list_documents(user_id=u1_id, include_public=False, tenant_id="tenant-a")
    assert [d["id"] for d in docs_a] == ["doc-ta"]

    sits_a = container.intelligence_service.list_situations(user_id=u1_id, tenant_id="tenant-a")
    assert [s["id"] for s in sits_a] == ["sit-ta"]

    wfs_a = container.intelligence_service.list_workflows(user_id=u1_id, tenant_id="tenant-a")
    assert [w["id"] for w in wfs_a] == ["wf-ta"]

    # Cross-user HTTP list & audit isolation check
    assert client.get("/api/v1/conversations", headers=u2["headers"]).json() == []
    assert client.get("/api/v1/documents?include_public=false", headers=u2["headers"]).json()["documents"] == []
    assert client.get("/api/v1/intelligence/situations", headers=u2["headers"]).json()["situations"] == []
    assert client.get("/api/v1/intelligence/workflows", headers=u2["headers"]).json()["workflows"] == []
    assert client.get("/api/v1/audit", headers=u2["headers"]).json()["audit_logs"] == []
