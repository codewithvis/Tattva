"""
Phase 9 Operational Reliability, Reconciliation, Notification Policies,
Workflow Task DAGs, Scheduled Runner, Feedback Loop & Audit Tests.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config import Config
from src.api.main import create_app
from src.migrations import rollback_migration_012, run_migrations
from src.proactive_monitor import ProactiveMonitor
from src.workflow_engine import WorkflowEngine


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    app = create_app(
        db_path=tmp_path / "tattva_p9.db",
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


def test_reconciliation_correlation_id_and_audit_api(api_client: TestClient) -> None:
    tok_a, _ = _register_and_login(api_client, "p9_alice")
    tok_b, _ = _register_and_login(api_client, "p9_bob")
    hdr_a = {"Authorization": f"Bearer {tok_a}", "X-Request-ID": "req-p9-trace-1"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    # Propose & approve Level 3 external dispatch -> execute -> uncertain
    prop = api_client.post(
        "/api/v1/actions",
        headers=hdr_a,
        json={
            "action_type": "prepare_external_dispatch",
            "title": "External Dispatch P9",
            "parameters": {"recipient": "a@b.com", "subject": "Hi", "body": "Body"},
        },
    ).json()["action"]
    act_id = prop["id"]
    assert api_client.post(f"/api/v1/actions/{act_id}/approval", headers=hdr_a, json={"decision": "approve"}).status_code == 200
    ex = api_client.post(
        f"/api/v1/actions/{act_id}/execute",
        headers=hdr_a,
        json={"simulate_uncertain": True},
    )
    assert ex.status_code == 200
    assert ex.json()["action"]["execution_status"] == "uncertain"

    # Cross-user reconciliation is blocked (403)
    assert api_client.post(
        f"/api/v1/actions/{act_id}/reconcile",
        headers=hdr_b,
        json={"outcome": "confirmed_success", "note": "Spoof"},
    ).status_code == 403

    # Unresolved keeps execution_status='uncertain'
    rec_unres = api_client.post(
        f"/api/v1/actions/{act_id}/reconcile",
        headers=hdr_a,
        json={"outcome": "unresolved", "note": "Still checking"},
    )
    assert rec_unres.status_code == 200
    assert rec_unres.json()["action"]["execution_status"] == "uncertain"

    # Confirmed success transitions to completed and records correlation_id in audit_logs
    rec_ok = api_client.post(
        f"/api/v1/actions/{act_id}/reconcile",
        headers=hdr_a,
        json={"outcome": "confirmed_success", "note": "Verified receipt"},
    )
    assert rec_ok.status_code == 200
    assert rec_ok.json()["action"]["execution_status"] == "completed"

    audit = api_client.get("/api/v1/audit?correlation_id=req-p9-trace-1", headers=hdr_a)
    assert audit.status_code == 200
    logs = audit.json()["audit_logs"]
    assert any(
        l["action"] in ("reconcile_confirmed_success", "manual_reconciliation_confirmed_success")
        and l["correlation_id"] == "req-p9-trace-1"
        for l in logs
    )
    assert api_client.get("/api/v1/audit", headers=hdr_b).json()["audit_logs"] == []


def test_notification_quiet_hours_atomic_daily_cap_and_snooze_resurface(api_client: TestClient) -> None:
    container = api_client.app.state.container
    mon = ProactiveMonitor(container.db)
    uid = "u-p9-notif"

    mon.update_preferences(
        user_id=uid,
        proactive_enabled=True,
        quiet_hours_start="22:00",
        quiet_hours_end="07:00",
        max_daily_notifications=2,
    )
    assert mon.is_within_quiet_hours("22:00", "07:00", "23:30") is True
    assert mon.is_within_quiet_hours("22:00", "07:00", "10:00") is False

    # Blocked during quiet hours
    assert (
        mon.create_notification(
            uid, "reminder", "Quiet Test", "Msg", enforce_policy=True, current_hhmm="23:15"
        )
        is None
    )

    # Atomic daily limit under concurrent execution: max_daily=2, 5 concurrent attempts -> at most 2 created
    def attempt_send(idx: int) -> str | None:
        return mon.create_notification(
            uid,
            "reminder",
            f"Alert {idx}",
            "Body",
            dedup_key=f"k-{idx}",
            enforce_policy=True,
            current_hhmm="12:00",
        )

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(attempt_send, range(5)))
    created_ids = [r for r in results if r is not None]
    assert len(created_ids) == 2

    # Snooze and resurface when snoozed_until has elapsed
    nid = created_ids[0]
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    assert mon.snooze_notification(uid, nid, past) is True
    resurfaced = mon.resurface_snoozed_notifications(uid)
    assert resurfaced == 1
    active = mon.list_notifications(uid)
    assert any(n["id"] == nid and n["status"] == "unread" for n in active)


def test_workflow_task_dag_and_scheduled_action_runner(api_client: TestClient) -> None:
    container = api_client.app.state.container
    tok_a, user_a = _register_and_login(api_client, "p9_wf_a")
    tok_b, _ = _register_and_login(api_client, "p9_wf_b")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    wf_engine = WorkflowEngine(container.db)
    wf_id = wf_engine.create_workflow(
        user_id=user_a["user_id"],
        title="Passport Renewal Plan",
        steps=[
            {"title": "Gather Docs", "requires_approval": False},
            {"title": "Submit Fee", "requires_approval": True, "dependencies": ["1"]},
        ],
    )
    tasks = api_client.get(f"/api/v1/intelligence/workflows/{wf_id}/tasks", headers=hdr_a).json()["tasks"]
    assert len(tasks) == 2
    t1_id, t2_id = tasks[0]["id"], tasks[1]["id"]

    # Cross-user task access is blocked (403)
    assert api_client.get(f"/api/v1/intelligence/workflows/{wf_id}/tasks", headers=hdr_b).status_code == 403

    # Step 2 blocked by dependency on Step 1
    assert (
        api_client.post(
            f"/api/v1/intelligence/workflows/tasks/{t2_id}/status",
            headers=hdr_a,
            json={"status": "completed"},
        ).status_code
        == 409
    )

    # Complete Step 1 -> Step 2 still requires explicit approval
    assert (
        api_client.post(
            f"/api/v1/intelligence/workflows/tasks/{t1_id}/status",
            headers=hdr_a,
            json={"status": "completed"},
        ).status_code
        == 200
    )
    assert (
        api_client.post(
            f"/api/v1/intelligence/workflows/tasks/{t2_id}/status",
            headers=hdr_a,
            json={"status": "completed"},
        ).status_code
        == 403
    )

    # Approve Step 2 then complete Step 2
    assert api_client.post(f"/api/v1/intelligence/workflows/tasks/{t2_id}/approve", headers=hdr_a).status_code == 200
    assert (
        api_client.post(
            f"/api/v1/intelligence/workflows/tasks/{t2_id}/status",
            headers=hdr_a,
            json={"status": "completed"},
        ).status_code
        == 200
    )

    # Scheduled action runner: propose due scheduled action, approve, run atomically once
    past_due = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    sch = api_client.post(
        "/api/v1/actions",
        headers=hdr_a,
        json={
            "action_type": "create_personal_task",
            "title": "Scheduled Task P9",
            "parameters": {"title": "Scheduled Task P9"},
            "scheduled_for": past_due,
        },
    ).json()["action"]
    assert sch["execution_status"] == "scheduled"
    assert api_client.post(f"/api/v1/actions/{sch['id']}/approval", headers=hdr_a, json={"decision": "approve"}).status_code == 200

    run1 = api_client.post("/api/v1/actions/run-scheduled", headers=hdr_a).json()
    assert run1["executed_count"] == 1
    assert run1["actions"][0]["execution_status"] == "completed"
    # Second run does not re-execute
    run2 = api_client.post("/api/v1/actions/run-scheduled", headers=hdr_a).json()
    assert run2["executed_count"] == 0


def test_recommendation_feedback_suppression_and_migration_12_rollback(api_client: TestClient) -> None:
    container = api_client.app.state.container
    tok, user = _register_and_login(api_client, "p9_fb")
    hdr = {"Authorization": f"Bearer {tok}"}

    # Insert a private expiring document to trigger a recommendation
    now = datetime.now(timezone.utc).isoformat()
    with container.db._connect() as conn:
        conn.execute(
            """
            INSERT INTO documents (id, owner_id, tenant_id, scope, source_type, document_name, file_name, file_hash, expiry_date, created_at)
            VALUES ('doc-fb-1', ?, ?, 'private', 'user_uploaded', 'Policy.pdf', 'p.pdf', 'h1', '2027-01-15', ?)
            """,
            (user["user_id"], user["tenant_id"], now),
        )
        conn.commit()

    recs1 = api_client.get("/api/v1/actions/recommendations", headers=hdr).json()["recommendations"]
    assert len(recs1) == 1
    rec = recs1[0]

    # Dismiss with current evidence_hash -> suppressed
    fb = api_client.post(
        f"/api/v1/actions/recommendations/{rec['recommendation_id']}/feedback",
        headers=hdr,
        json={"decision": "dismissed", "evidence_hash": rec["evidence_hash"], "suppress_days": 7},
    )
    assert fb.status_code == 200
    assert api_client.get("/api/v1/actions/recommendations", headers=hdr).json()["recommendations"] == []

    # Renewed evidence (expiry_date changes) -> automatically unsuppresses!
    with container.db._connect() as conn:
        conn.execute("UPDATE documents SET expiry_date = '2026-12-30' WHERE id = 'doc-fb-1'")
        conn.commit()
    recs2 = api_client.get("/api/v1/actions/recommendations", headers=hdr).json()["recommendations"]
    assert len(recs2) == 1

    # Admin diagnostics includes action_executions & audit_events_total
    container.auth_service.auth.register_user("admin_p9", "AdminPass!123", "Admin", role="admin")
    admin_tok = container.auth_service.login("admin_p9", "AdminPass!123")["access_token"]
    diag = api_client.get("/api/v1/admin/diagnostics", headers={"Authorization": f"Bearer {admin_tok}"}).json()
    assert "action_executions" in diag
    assert "audit_events_total" in diag

    # Migration 12 rollback and reapply
    with container.db._connect() as conn:
        assert rollback_migration_012(conn) is True
        applied = run_migrations(conn)
        assert 12 in applied
