"""
Phase 10 Tests: Worker Leases, Fencing Tokens, Retry Backoff, Dead-Letter Queue,
Persistent Scheduler, Lifespan Shutdown, SSRF/DNS-Rebinding, HMAC Replay,
Encryption Key Rotation, Connector Isolation, and Admin Operations Dashboard.
"""
from __future__ import annotations

import os
import socket
import time

os.environ.setdefault("TATTVA_ENV", "test")
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from config import Config
from src.api.main import create_app
from src.connectors.crypto import CryptoConfigError, decrypt_secret, encrypt_secret, rotate_encrypted_secret
from src.connectors.ssrf import SSRFError, build_pinned_request_target, validate_https_destination
from src.connectors.webhook import MAX_WEBHOOK_RESPONSE_BYTES, WebhookConnector, sign_webhook_payload, verify_webhook_signature
from src.jobs import BackgroundJobManager, StaleFenceError
from src.migrations import rollback_migration_013, run_migrations
from src.services.connector_service import ConnectorService
from src.worker import TattvaSchedulerWorker, normalize_schedule_to_utc


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    app = create_app(
        db_path=tmp_path / "tattva_p10.db",
        vector_dir=tmp_path / "vectorstore",
        kg_path=tmp_path / "vectorstore" / "knowledge_graph.json",
        upload_dir=tmp_path / "uploads",
        enable_scheduler=False,
    )
    return TestClient(app)


def _register_and_login(client: TestClient, username: str, password: str = "StrongPass!123") -> tuple[str, dict]:
    r = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": password, "display_name": username.title()},
    )
    assert r.status_code == 201, r.text
    l = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert l.status_code == 200, l.text
    data = l.json()
    return data["access_token"], data["user"]


def test_worker_lease_renewal_fencing_backoff_and_dead_letter(api_client: TestClient) -> None:
    container = api_client.app.state.container
    jobs: BackgroundJobManager = container.jobs

    # 1. Atomic claiming + lease renewal + fencing token protection
    job, _ = jobs.submit_job("lease_job", owner_id="u1", payload={"x": 1}, max_attempts=2)
    t0 = datetime.now(timezone.utc)
    claimed1 = jobs.claim_job_with_lease(job["id"], "u1", worker_id="w1", lease_seconds=10, now_dt=t0)
    assert claimed1["fencing_token"] == 1
    assert claimed1["worker_id"] == "w1"

    new_exp = jobs.renew_lease(job["id"], worker_id="w1", fencing_token=1, lease_seconds=10, now_dt=t0 + timedelta(seconds=5))
    assert new_exp > claimed1["lease_expires_at"]

    # Concurrent claim before lease expires fails
    with pytest.raises(RuntimeError, match="already running"):
        jobs.claim_job_with_lease(job["id"], "u1", worker_id="w2", lease_seconds=10, now_dt=t0 + timedelta(seconds=6))

    # After lease expires, w2 claims with fencing_token=2; stale w1 is fenced out!
    claimed2 = jobs.claim_job_with_lease(job["id"], "u1", worker_id="w2", lease_seconds=10, now_dt=t0 + timedelta(seconds=20))
    assert claimed2["fencing_token"] == 2
    with pytest.raises(StaleFenceError):
        jobs.complete_fenced_job(job["id"], "u1", worker_id="w1", fencing_token=1, result={"stale": True})
    with pytest.raises(StaleFenceError):
        jobs.renew_lease(job["id"], worker_id="w1", fencing_token=1)

    # w2 fails -> attempts == max_attempts (2) -> transitions to dead_letter
    dl = jobs.fail_fenced_job(job["id"], "u1", worker_id="w2", fencing_token=2, exc=RuntimeError("boom whsec_secret123"))
    assert dl["status"] == "dead_letter"
    assert "whsec_secret123" not in dl["error_message"]

    # Admin dead-letter retry resets to pending
    reset = jobs.retry_dead_letter(job["id"])
    assert reset["status"] == "pending"
    assert reset["attempts"] == 0

    # 2. Exponential backoff check
    assert jobs.compute_backoff_seconds(1, base_seconds=5) == 5
    assert jobs.compute_backoff_seconds(2, base_seconds=5) == 10
    assert jobs.compute_backoff_seconds(3, base_seconds=5) == 20

    # 3. Worker crash recovery (`recover_expired_leases`)
    j_exp, _ = jobs.submit_job("exp_job", owner_id="u1", payload={})
    jobs.claim_job_with_lease(j_exp["id"], "u1", worker_id="w-crashed", lease_seconds=5, now_dt=t0)
    recovered = jobs.recover_expired_leases(now_iso=(t0 + timedelta(seconds=30)).isoformat())
    assert recovered >= 1
    assert jobs.get_job(j_exp["id"], "u1")["status"] == "failed"


def test_scheduler_lifespan_shutdown_timezone_and_missed_schedule_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")

    # Verify FastAPI lifespan starts and gracefully stops scheduler worker
    app = create_app(
        db_path=tmp_path / "life.db",
        vector_dir=tmp_path / "vs",
        kg_path=tmp_path / "vs" / "kg.json",
        upload_dir=tmp_path / "up",
        enable_scheduler=True,
    )
    with TestClient(app) as client:
        assert app.state.container.scheduler_worker.is_running() is True
        assert client.get("/api/v1/health").status_code == 200
    assert app.state.container.scheduler_worker.is_running() is False

    # Timezone normalization to UTC
    utc_str = normalize_schedule_to_utc("2026-06-01T12:00:00", "Asia/Kolkata")
    assert utc_str.startswith("2026-06-01T06:30:00")

    # Missed-schedule recovery & duplicate prevention
    sched = TattvaSchedulerWorker(app.state.container.db, poll_interval_seconds=60.0)
    past = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
    act = sched.actions.propose_action(
        owner_id="u-sched",
        action_type="create_personal_task",
        title="Missed Task",
        parameters={"title": "Missed Task"},
        scheduled_for=past,
    )
    sched.actions.decide_approval(act["id"], "u-sched", "approve")

    tick1 = sched.run_tick()
    assert tick1["due_actions_executed"] == 1
    tick2 = sched.run_tick()
    assert tick2["due_actions_executed"] == 0


def test_ssrf_dns_rebinding_hmac_replay_and_crypto_rotation() -> None:
    # SSRF: HTTP, localhost, private IP, IPv6 loopback/mapped, metadata host, unsafe port blocked
    for bad_url in (
        "http://example.com/hook",
        "https://localhost/hook",
        "https://127.0.0.1/hook",
        "https://[::1]/hook",
        "https://[::ffff:127.0.0.1]/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://metadata.google.internal/computeMetadata/v1",
        "https://10.0.0.5/hook",
        "https://hooks.example.com:22/hook",
        "https://user:pass@example.com/hook",
    ):
        with pytest.raises(SSRFError):
            validate_https_destination(bad_url)

    # DNS rebinding defense: mixed DNS answers (1 public + 1 private) -> blocked!
    def fake_mixed_dns(*_args, **_kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", 443)),
        ]

    with pytest.raises(SSRFError, match="rebinding"):
        validate_https_destination("https://rebind.example.com/hook", resolver=fake_mixed_dns)

    # Public IPv4 & IPv6 DNS succeeds and pins to IP
    def fake_public_dns(*_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    norm, ips = validate_https_destination("https://hooks.example.com/v1", resolver=fake_public_dns)
    assert norm == "https://hooks.example.com/v1"
    assert ips == ["93.184.216.34"]
    pinned_url, host_hdr, sni = build_pinned_request_target(norm, ips)
    assert pinned_url == "https://93.184.216.34/v1"
    assert host_hdr == "hooks.example.com"
    assert sni == "hooks.example.com"

    # HMAC signature + replay window
    body = b'{"event":"test"}'
    now_ts = int(time.time())
    sig = sign_webhook_payload("whsec_super_secret_key_123", now_ts, body)
    assert verify_webhook_signature("whsec_super_secret_key_123", now_ts, body, sig, now_ts=now_ts) is True
    assert verify_webhook_signature("whsec_super_secret_key_123", now_ts - 600, body, sig, now_ts=now_ts) is False

    # Webhook timeout -> honest uncertain outcome
    def timeout_post(*_args, **_kwargs):
        raise httpx.ReadTimeout("timed out")

    wc_to = WebhookConnector(resolver=fake_public_dns, http_post=timeout_post)
    assert wc_to.execute("https://hooks.example.com/v1", "whsec_super_secret_key_123", {"a": 1}, "idem-1").state == "uncertain"

    # Webhook redirect (302) -> blocked as failed
    class _FakeResp:
        def __init__(self, status_code: int, content: bytes = b"{}") -> None:
            self.status_code = status_code
            self.content = content

    wc_redir = WebhookConnector(resolver=fake_public_dns, http_post=lambda *_a, **_k: _FakeResp(302))
    assert wc_redir.execute("https://hooks.example.com/v1", "whsec_super_secret_key_123", {"a": 1}, "idem-2").state == "failed"

    # Oversized response (> 64 KB) -> uncertain
    wc_big = WebhookConnector(resolver=fake_public_dns, http_post=lambda *_a, **_k: _FakeResp(200, b"x" * (MAX_WEBHOOK_RESPONSE_BYTES + 1)))
    assert wc_big.execute("https://hooks.example.com/v1", "whsec_super_secret_key_123", {"a": 1}, "idem-3").state == "uncertain"

    # HTTP 200 -> 'submitted' (NOT 'verified_delivered' or 'completed')
    captured_urls: list[str] = []

    def ok_post(url, **_kwargs):
        captured_urls.append(url)
        return _FakeResp(200, b'{"accepted":true}')

    wc_ok = WebhookConnector(resolver=fake_public_dns, http_post=ok_post)
    ok_res = wc_ok.execute("https://hooks.example.com/v1", "whsec_super_secret_key_123", {"a": 1}, "idem-4")
    assert ok_res.state == "submitted"
    assert ok_res.evidence["delivery_verified"] is False
    assert captured_urls == ["https://93.184.216.34/v1"]

    # AES-256-GCM encryption at rest, AAD binding, tampered ciphertext, missing/invalid key, rotation
    enc1 = encrypt_secret("my-secret-token", key_version=1, aad_context="u1:c1")
    assert enc1.startswith("gcm:v1:")
    assert "my-secret-token" not in enc1
    assert decrypt_secret(enc1, aad_context="u1:c1") == "my-secret-token"

    # AAD mismatch rejected
    with pytest.raises(ValueError, match="authentication tag mismatch"):
        decrypt_secret(enc1, aad_context="u2:c1")

    # Tampered ciphertext rejected
    tampered = enc1[:-4] + ("AAAA" if enc1[-4:] != "AAAA" else "BBBB")
    with pytest.raises(ValueError):
        decrypt_secret(tampered, aad_context="u1:c1")

    # Missing key in strict mode / invalid short key rejected
    with pytest.raises(CryptoConfigError):
        encrypt_secret("secret", key_version=1, require_configured_key=True)
    with pytest.raises(CryptoConfigError):
        encrypt_secret("secret", key_version=1, override_secret="short")

    enc2 = rotate_encrypted_secret(enc1, new_key_version=2, aad_context="u1:c1")
    assert enc2.startswith("gcm:v2:")
    assert decrypt_secret(enc2, aad_context="u1:c1") == "my-secret-token"


def test_connector_isolation_admin_operations_and_migration_13(api_client: TestClient) -> None:
    container = api_client.app.state.container
    tok_a, _ = _register_and_login(api_client, "p10_alice")
    tok_b, _ = _register_and_login(api_client, "p10_bob")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    # Override resolver on container's connector_service so test doesn't need live internet DNS
    def fake_public_dns(*_args, **_kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    container.connector_service.webhook.resolver = fake_public_dns

    # SSRF attempt via API blocked (400)
    assert api_client.post(
        "/api/v1/connectors/webhook",
        headers=hdr_a,
        json={"display_name": "Bad", "endpoint_url": "http://127.0.0.1/hook", "signing_secret": "1234567890123456"},
    ).status_code == 400

    # Create valid connector -> secret NEVER exposed in response
    cr = api_client.post(
        "/api/v1/connectors/webhook",
        headers=hdr_a,
        json={"display_name": "Alice Hook", "endpoint_url": "https://hooks.example.com/alice", "signing_secret": "whsec_alice_secret_123456"},
    )
    assert cr.status_code == 201
    conn_obj = cr.json()["connector"]
    assert "encrypted_secret" not in conn_obj
    assert "whsec_alice_secret" not in str(conn_obj)
    cid = conn_obj["id"]

    # Cross-user connector access/rotation/disconnect blocked (403)
    assert api_client.post(f"/api/v1/connectors/{cid}/health", headers=hdr_b).status_code == 403
    assert api_client.post(f"/api/v1/connectors/{cid}/rotate-key", headers=hdr_b, json={"new_key_version": 2}).status_code == 403
    assert api_client.delete(f"/api/v1/connectors/{cid}", headers=hdr_b).status_code == 403

    # Rotate key & health check
    rot = api_client.post(f"/api/v1/connectors/{cid}/rotate-key", headers=hdr_a, json={"new_key_version": 2})
    assert rot.status_code == 200
    assert rot.json()["connector"]["key_version"] == 2
    assert api_client.post(f"/api/v1/connectors/{cid}/health", headers=hdr_a).json()["healthy"] is True

    # Admin Operations Dashboard requires admin role
    assert api_client.get("/api/v1/admin/operations", headers=hdr_a).status_code == 403
    container.auth_service.auth.register_user("admin_p10", "AdminPass!123", "Admin", role="admin")
    admin_tok = container.auth_service.login("admin_p10", "AdminPass!123")["access_token"]
    ops = api_client.get("/api/v1/admin/operations", headers={"Authorization": f"Bearer {admin_tok}"})
    assert ops.status_code == 200
    ops_data = ops.json()
    assert "scheduler" in ops_data
    assert "dead_letter_jobs" in ops_data
    assert "uncertain_actions" in ops_data
    assert len(ops_data["connectors"]) == 1

    # Disconnect performs soft revocation (status='revoked', secret wiped)
    assert api_client.delete(f"/api/v1/connectors/{cid}", headers=hdr_a).status_code == 200
    conns_after = api_client.get("/api/v1/connectors", headers=hdr_a).json()["connectors"]
    assert len(conns_after) == 1
    assert conns_after[0]["status"] == "revoked"
    assert "encrypted_secret" not in conns_after[0]

    # Migration 13 rollback drops added columns & tables cleanly without harming existing data
    with container.db._connect() as conn:
        user_count_before = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        assert rollback_migration_013(conn) is True
        job_cols = {r[1] for r in conn.execute("PRAGMA table_info(background_jobs)").fetchall()}
        assert "fencing_token" not in job_cols
        assert "worker_id" not in job_cols
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == user_count_before
        applied = run_migrations(conn)
        assert 13 in applied
        job_cols_after = {r[1] for r in conn.execute("PRAGMA table_info(background_jobs)").fetchall()}
        assert "fencing_token" in job_cols_after
