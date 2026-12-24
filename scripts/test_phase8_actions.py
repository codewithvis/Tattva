"""
Phase 8 Action Intelligence, Parameter-Bound Approvals, Idempotent Execution,
Proactive Recommendations, Notifications, and Security/Reliability Tests.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config import Config
from src.action_engine import ActionEngine
from src.api.main import create_app
from src.migrations import rollback_migration_011, run_migrations


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    app = create_app(
        db_path=tmp_path / "tattva_p8.db",
        vector_dir=tmp_path / "vectorstore",
        kg_path=tmp_path / "vectorstore" / "knowledge_graph.json",
        upload_dir=tmp_path / "uploads",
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


def test_action_registry_approval_binding_and_replay_protection(api_client: TestClient) -> None:
    tok_a, _ = _register_and_login(api_client, "p8_alice")
    tok_b, _ = _register_and_login(api_client, "p8_bob")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    reg = api_client.get("/api/v1/actions/registry", headers=hdr_a)
    assert reg.status_code == 200
    assert any(a["action_type"] == "schedule_reminder" and a["risk_level"] == 2 for a in reg.json()["actions"])

    # Invalid action or missing required parameter returns 400
    assert api_client.post(
        "/api/v1/actions",
        headers=hdr_a,
        json={"action_type": "unknown_action", "title": "Bad", "parameters": {}},
    ).status_code == 400

    # Propose Level 2 action (requires explicit approval)
    prop = api_client.post(
        "/api/v1/actions",
        headers=hdr_a,
        json={
            "action_type": "schedule_reminder",
            "title": "Renew Driving Licence",
            "parameters": {"title": "Renew DL", "message": "Expires next month"},
            "reason": "DL expiry detected.",
            "evidence": ["doc:dl-1"],
        },
    )
    assert prop.status_code == 201
    act = prop.json()["action"]
    act_id = act["id"]
    assert act["approval_status"] == "pending"
    assert act["risk_level"] == 2

    # Unapproved execution is blocked (403)
    assert api_client.post(f"/api/v1/actions/{act_id}/execute", headers=hdr_a).status_code == 403

    # Cross-user approval/execution is blocked (403)
    assert api_client.post(
        f"/api/v1/actions/{act_id}/approval",
        headers=hdr_b,
        json={"decision": "approve"},
    ).status_code == 403
    assert api_client.post(f"/api/v1/actions/{act_id}/execute", headers=hdr_b).status_code == 403

    # Approve, then mutate parameters -> prior approval MUST be invalidated
    app_res = api_client.post(
        f"/api/v1/actions/{act_id}/approval",
        headers=hdr_a,
        json={"decision": "approve"},
    )
    assert app_res.status_code == 200
    assert app_res.json()["action"]["approval_status"] == "approved"

    # Replay approval is blocked (403)
    assert api_client.post(
        f"/api/v1/actions/{act_id}/approval",
        headers=hdr_a,
        json={"decision": "approve"},
    ).status_code == 403

    # Parameter tampering / update invalidates approval
    upd = api_client.patch(
        f"/api/v1/actions/{act_id}/parameters",
        headers=hdr_a,
        json={"parameters": {"title": "Renew DL Changed", "message": "Modified message"}},
    )
    assert upd.status_code == 200
    assert upd.json()["action"]["approval_status"] == "pending"
    assert api_client.post(f"/api/v1/actions/{act_id}/execute", headers=hdr_a).status_code == 403

    # Re-approve and execute; duplicate execute returns completed idempotently
    assert api_client.post(
        f"/api/v1/actions/{act_id}/approval",
        headers=hdr_a,
        json={"decision": "approve"},
    ).status_code == 200

    ex1 = api_client.post(f"/api/v1/actions/{act_id}/execute", headers=hdr_a)
    assert ex1.status_code == 200
    assert ex1.json()["action"]["execution_status"] == "completed"

    ex2 = api_client.post(f"/api/v1/actions/{act_id}/execute", headers=hdr_a)
    assert ex2.status_code == 200
    assert ex2.json()["action"]["execution_status"] == "completed"

    # Notification was created for Alice and isolated from Bob
    notifs_a = api_client.get("/api/v1/notifications", headers=hdr_a).json()["notifications"]
    assert len(notifs_a) == 1
    assert api_client.get("/api/v1/notifications", headers=hdr_b).json()["notifications"] == []


def test_uncertain_external_outcome_and_expired_approval(api_client: TestClient) -> None:
    container = api_client.app.state.container
    tok, user = _register_and_login(api_client, "p8_ext")
    hdr = {"Authorization": f"Bearer {tok}"}

    # Level 3 external dispatch with simulate_uncertain=True -> explicit 'uncertain' state, non-retryable
    prop = api_client.post(
        "/api/v1/actions",
        headers=hdr,
        json={
            "action_type": "prepare_external_dispatch",
            "title": "Send External Notice",
            "parameters": {"recipient": "office@example.com", "subject": "Query", "body": "Hello"},
        },
    ).json()["action"]
    act_id = prop["id"]
    assert api_client.post(f"/api/v1/actions/{act_id}/approval", headers=hdr, json={"decision": "approve"}).status_code == 200
    ex = api_client.post(
        f"/api/v1/actions/{act_id}/execute",
        headers=hdr,
        json={"simulate_uncertain": True},
    )
    assert ex.status_code == 200
    assert ex.json()["action"]["execution_status"] == "uncertain"
    # Retrying non-retryable uncertain action is blocked (409)
    assert api_client.post(f"/api/v1/actions/{act_id}/execute", headers=hdr).status_code == 409

    # Expired approval cannot be approved
    engine = ActionEngine(container.db, container.jobs)
    exp_act = engine.propose_action(
        owner_id=user["user_id"],
        action_type="create_personal_task",
        title="Expired Task",
        parameters={"title": "Expired"},
    )
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with container.db._connect() as conn:
        conn.execute("UPDATE action_requests SET approval_expires_at = ? WHERE id = ?", (past, exp_act["id"]))
        conn.commit()
    with pytest.raises(PermissionError, match="expired"):
        engine.decide_approval(exp_act["id"], user["user_id"], "approve")


def test_notification_preferences_and_migration_11_rollback(api_client: TestClient) -> None:
    tok, _ = _register_and_login(api_client, "p8_prefs")
    hdr = {"Authorization": f"Bearer {tok}"}

    upd = api_client.put(
        "/api/v1/notifications/preferences",
        headers=hdr,
        json={
            "proactive_enabled": False,
            "quiet_hours_start": "22:00",
            "quiet_hours_end": "07:00",
            "max_daily_notifications": 5,
        },
    )
    assert upd.status_code == 200
    assert upd.json()["preferences"]["proactive_enabled"] is False
    assert api_client.get("/api/v1/actions/recommendations", headers=hdr).json()["recommendations"] == []

    # Rollback & reapply Migration 11
    container = api_client.app.state.container
    with container.db._connect() as conn:
        assert rollback_migration_011(conn) is True
        applied = run_migrations(conn)
        assert 11 in applied
