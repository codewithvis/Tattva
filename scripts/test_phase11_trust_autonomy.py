"""
Phase 11 Tests: Trusted Integrations, Inbound Signed Receipts, Conflict Handling,
Connector Soft Revocation, Manual Reconciliation Safeguards, Governed Autonomy
(Level 0-1 Only, Atomic Quotas, Kill Switch), Recommendation Outcome Tracking,
Credential-Expiry Monitoring, and Migration 14 Rollback.
"""
from __future__ import annotations

import json
import os
import socket

os.environ.setdefault("TATTVA_ENV", "test")
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config import Config
from src.action_engine import ActionEngine
from src.api.main import create_app
from src.connectors.webhook import sign_webhook_payload
from src.migrations import rollback_migration_014, run_migrations
from src.proactive_monitor import ProactiveMonitor


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    app = create_app(
        db_path=tmp_path / "tattva_p11.db",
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


def _setup_webhook_dispatch(
    api_client: TestClient,
    hdr: dict[str, str],
    secret: str = "whsec_p11_secret_123456",
) -> tuple[str, str, str]:
    container = api_client.app.state.container

    def fake_dns(*_a, **_k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    class _FakeResp:
        status_code = 200
        content = b'{"accepted":true}'

    container.connector_service.webhook.resolver = fake_dns
    container.connector_service.webhook.http_post = lambda *_a, **_k: _FakeResp()

    soon = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    c_resp = api_client.post(
        "/api/v1/connectors/webhook",
        headers=hdr,
        json={
            "display_name": "P11 Hook",
            "endpoint_url": "https://hooks.example.com/p11",
            "signing_secret": secret,
            "receipt_signing_secret": secret,
            "credential_expires_at": soon,
        },
    )
    assert c_resp.status_code == 201
    cid = c_resp.json()["connector"]["id"]

    # Propose & approve Level 3 webhook_dispatch
    prop = api_client.post(
        "/api/v1/actions",
        headers=hdr,
        json={
            "action_type": "webhook_dispatch",
            "title": "Dispatch Hook",
            "parameters": {"connector_id": cid, "payload": {"hello": "world"}},
        },
    ).json()["action"]
    aid = prop["id"]
    assert api_client.post(f"/api/v1/actions/{aid}/approval", headers=hdr, json={"decision": "approve"}).status_code == 200

    # Execute via ConnectorService-wired engine -> 'submitted' (NOT 'verified_delivered')
    # Monkeypatch WebhookConnector inside ActionEngine's ConnectorService call via class/module?
    # Better: patch ConnectorService.dispatch_webhook on the module or execute via container.connector_service directly
    # Let's execute through ActionEngine with patched WebhookConnector
    import src.connectors.webhook as wh_mod

    orig_init = wh_mod.WebhookConnector.__init__

    def patched_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        self.resolver = fake_dns
        self.http_post = lambda *_a, **_k: _FakeResp()

    wh_mod.WebhookConnector.__init__ = patched_init
    try:
        ex = api_client.post(f"/api/v1/actions/{aid}/execute", headers=hdr)
    finally:
        wh_mod.WebhookConnector.__init__ = orig_init

    assert ex.status_code == 200
    act = ex.json()["action"]
    assert act["execution_status"] == "submitted"
    ext_ref = act["result"]["external_ref"]
    return cid, aid, ext_ref


def test_inbound_signed_receipts_replay_conflict_and_reconciliation(api_client: TestClient) -> None:
    tok_a, _ = _register_and_login(api_client, "p11_alice")
    tok_b, _ = _register_and_login(api_client, "p11_bob")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}
    secret = "whsec_p11_secret_123456"

    cid, aid, ext_ref = _setup_webhook_dispatch(api_client, hdr_a, secret=secret)

    # 1. Forged signature rejected (401)
    now_ts = int(time.time())
    body1 = json.dumps({"event_id": "evt-1", "delivery_id": ext_ref, "outcome": "verified_delivered"}).encode()
    assert (
        api_client.post(
            f"/api/v1/connectors/{cid}/receipts",
            content=body1,
            headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": "v1=deadbeef"},
        ).status_code
        == 401
    )

    # 2. Expired timestamp rejected (401)
    old_ts = now_ts - 600
    old_sig = sign_webhook_payload(secret, old_ts, body1)
    assert (
        api_client.post(
            f"/api/v1/connectors/{cid}/receipts",
            content=body1,
            headers={"X-TATTVA-Timestamp": str(old_ts), "X-TATTVA-Signature": old_sig},
        ).status_code
        == 401
    )

    # 3. Mismatched delivery_id rejected (404)
    bad_ref_body = json.dumps({"event_id": "evt-badref", "delivery_id": "wh-nonexistent", "outcome": "verified_delivered"}).encode()
    bad_ref_sig = sign_webhook_payload(secret, now_ts, bad_ref_body)
    assert (
        api_client.post(
            f"/api/v1/connectors/{cid}/receipts",
            content=bad_ref_body,
            headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": bad_ref_sig},
        ).status_code
        == 404
    )

    # 4. Valid signed receipt -> verified_delivered, and duplicate event_id is idempotent
    sig1 = sign_webhook_payload(secret, now_ts, body1)
    r1 = api_client.post(
        f"/api/v1/connectors/{cid}/receipts",
        content=body1,
        headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sig1},
    )
    assert r1.status_code == 200
    assert r1.json()["execution_status"] == "verified_delivered"
    assert r1.json()["duplicate"] is False

    # Replay / duplicate concurrent receipts
    def send_dup(_i: int) -> bool:
        resp = api_client.post(
            f"/api/v1/connectors/{cid}/receipts",
            content=body1,
            headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sig1},
        )
        assert resp.status_code == 200
        return bool(resp.json()["duplicate"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(send_dup, [1, 2]))

    # 5. Contradictory receipt (different event_id reporting 'failed') -> 'conflicted'
    body2 = json.dumps({"event_id": "evt-2", "delivery_id": ext_ref, "outcome": "failed"}).encode()
    sig2 = sign_webhook_payload(secret, now_ts, body2)
    r2 = api_client.post(
        f"/api/v1/connectors/{cid}/receipts",
        content=body2,
        headers={"X-TATTVA-Timestamp": str(now_ts), "X-TATTVA-Signature": sig2},
    )
    assert r2.status_code == 200
    assert r2.json()["execution_status"] == "conflicted"

    # 6. Manual reconciliation: requires non-empty note, blocks cross-user, preserves prior receipts
    assert (
        api_client.post(
            f"/api/v1/actions/{aid}/reconcile",
            headers=hdr_a,
            json={"outcome": "confirmed_success", "note": ""},
        ).status_code
        == 422
    )
    assert (
        api_client.post(
            f"/api/v1/actions/{aid}/reconcile",
            headers=hdr_b,
            json={"outcome": "confirmed_success", "note": "Bob spoof"},
        ).status_code
        == 403
    )
    rec_ok = api_client.post(
        f"/api/v1/actions/{aid}/reconcile",
        headers=hdr_a,
        json={"outcome": "confirmed_success", "note": "Verified with receiver portal.", "evidence_ref": "ticket-99"},
    )
    assert rec_ok.status_code == 200
    act_after = rec_ok.json()["action"]
    assert act_after["execution_status"] == "completed"
    assert len(act_after["result"]["receipts"]) == 2
    assert act_after["result"]["reconciliation"]["evidence_kind"] == "manual_reconciliation"


def test_connector_soft_revocation_cancels_queued_work(api_client: TestClient) -> None:
    container = api_client.app.state.container
    tok_a, user_a = _register_and_login(api_client, "p11_rev_a")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}

    def fake_dns(*_a, **_k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    container.connector_service.webhook.resolver = fake_dns
    cid = api_client.post(
        "/api/v1/connectors/webhook",
        headers=hdr_a,
        json={"display_name": "Revoke Hook", "endpoint_url": "https://hooks.example.com/rev", "signing_secret": "whsec_revoke_secret_1234"},
    ).json()["connector"]["id"]

    # Queue a scheduled action & pending job referencing cid
    act = api_client.post(
        "/api/v1/actions",
        headers=hdr_a,
        json={
            "action_type": "webhook_dispatch",
            "title": "Queued Dispatch",
            "parameters": {"connector_id": cid, "payload": {"k": 1}},
            "scheduled_for": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        },
    ).json()["action"]
    job, _ = container.jobs.submit_job("action_webhook_dispatch", user_a["user_id"], payload={"connector_id": cid})

    # Revoke connector -> idempotent, wipes secret, cancels action & job
    assert api_client.delete(f"/api/v1/connectors/{cid}", headers=hdr_a).status_code == 200
    assert api_client.delete(f"/api/v1/connectors/{cid}", headers=hdr_a).status_code == 200

    assert api_client.get(f"/api/v1/actions/{act['id']}", headers=hdr_a).json()["action"]["approval_status"] == "cancelled"
    assert container.jobs.get_job(job["id"], user_a["user_id"])["status"] == "failed"

    # Dispatching fails closed
    with pytest.raises(RuntimeError, match="revoked"):
        container.connector_service.dispatch_webhook(cid, user_a["user_id"], {"x": 1}, "idem-rev")


def test_governed_autonomy_atomic_quotas_kill_switch_and_metrics(api_client: TestClient) -> None:
    container = api_client.app.state.container
    tok_a, user_a = _register_and_login(api_client, "p11_auto_a")
    tok_b, _ = _register_and_login(api_client, "p11_auto_b")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    # Policy creation requires explicit_confirmation=True and max_risk_level <= 1
    assert (
        api_client.post(
            "/api/v1/autonomy/policies",
            headers=hdr_a,
            json={"action_type": "create_personal_task", "max_risk_level": 1, "max_daily_executions": 2, "explicit_confirmation": False},
        ).status_code
        == 403
    )
    assert (
        api_client.post(
            "/api/v1/autonomy/policies",
            headers=hdr_a,
            json={"action_type": "schedule_reminder", "max_risk_level": 2, "max_daily_executions": 2, "explicit_confirmation": True},
        ).status_code
        == 422
    )

    pol = api_client.post(
        "/api/v1/autonomy/policies",
        headers=hdr_a,
        json={"action_type": "create_personal_task", "max_risk_level": 1, "max_daily_executions": 2, "explicit_confirmation": True},
    ).json()["policy"]
    pol_id = pol["id"]

    # Cross-user policy revocation blocked (403)
    assert api_client.delete(f"/api/v1/autonomy/policies/{pol_id}", headers=hdr_b).status_code == 403

    # Level 2 action ALWAYS requires explicit approval even with policy active
    lvl2 = api_client.post(
        "/api/v1/actions",
        headers=hdr_a,
        json={"action_type": "schedule_reminder", "title": "Lvl2", "parameters": {"title": "Lvl2", "message": "Msg"}},
    ).json()["action"]
    assert lvl2["approval_status"] == "pending"

    # Level 1 action auto-matches policy -> approval_status == 'not_required'
    # Create 4 actions, execute concurrently -> quota=2 allows ONLY 2, blocks 2!
    action_ids: list[str] = []
    for i in range(4):
        a = api_client.post(
            "/api/v1/actions",
            headers=hdr_a,
            json={
                "action_type": "create_personal_task",
                "title": f"Auto Task {i}",
                "parameters": {"title": f"Auto Task {i}"},
                "recommendation_id": f"rec-auto-{i}",
            },
        ).json()["action"]
        assert a["approval_status"] == "not_required"
        assert a["autonomy_policy_id"] == pol_id
        action_ids.append(a["id"])

    def exec_one(aid: str) -> int:
        return api_client.post(f"/api/v1/actions/{aid}/execute", headers=hdr_a).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = sorted(pool.map(exec_one, action_ids))
    assert codes == [200, 200, 403, 403]

    # Recommendation observational metrics
    metrics = api_client.get("/api/v1/actions/recommendations/metrics", headers=hdr_a).json()
    assert metrics["methodology"] == "observational_association"
    assert metrics["proposed"] == 4
    assert metrics["executed"] == 2

    # Kill switch halts autonomous execution
    assert api_client.post("/api/v1/autonomy/kill-switch", headers=hdr_a, json={"enabled": True, "scope": "user"}).status_code == 200
    assert api_client.get("/api/v1/autonomy/kill-switch", headers=hdr_a).json()["halted"] is True

    # Credential-expiry notification check
    def fake_dns(*_a, **_k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    container.connector_service.webhook.resolver = fake_dns
    soon = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
    api_client.post(
        "/api/v1/connectors/webhook",
        headers=hdr_a,
        json={"display_name": "Expiring Hook", "endpoint_url": "https://hooks.example.com/exp", "signing_secret": "whsec_expiring_12345678", "credential_expires_at": soon},
    )
    chk = api_client.post("/api/v1/notifications/check", headers=hdr_a).json()
    assert chk["created"] >= 1

    # Migration 14 rollback and reapplication
    with container.db._connect() as conn:
        assert rollback_migration_014(conn) is True
        applied = run_migrations(conn)
        assert 14 in applied
