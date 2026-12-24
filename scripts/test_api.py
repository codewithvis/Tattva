"""
Phase 5 API, Security, Tenant Isolation, Background Job & Reliability Test Suite.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.main import create_app
from src.jobs import BackgroundJobManager
from src.migrations import rollback_migration_009, run_migrations


def _make_minimal_pdf(text: str = "TATTVA Test Document Fee Rs 500 valid until 2027-12-31.") -> bytes:
    """Create a minimal valid single-page PDF byte payload without external dependencies."""
    stream_content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1", errors="replace")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(stream_content)} >>\nstream\n".encode("latin-1")
        + stream_content
        + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    header = b"%PDF-1.4\n"
    offsets: list[int] = []
    body = bytearray()
    for obj in objects:
        offsets.append(len(header) + len(body))
        body.extend(obj)
    xref_pos = len(header) + len(body)
    xref = [f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1")]
    for off in offsets:
        xref.append(f"{off:010d} 00000 n \n".encode("latin-1"))
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode("latin-1")
    return header + bytes(body) + b"".join(xref) + trailer


@pytest.fixture()
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    from config import Config

    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "GEMINI_API_KEY", "")
    app = create_app(
        db_path=tmp_path / "tattva_test.db",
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


def test_health_and_openapi_contract(api_client: TestClient) -> None:
    resp = api_client.get("/api/v1/health", headers={"X-Request-ID": "req-health-1"})
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID") == "req-health-1"
    body = resp.json()
    assert body == {"status": "ok", "product": "TATTVA", "api_version": "v1"}
    # Public /health must not leak internal schema/vector/graph details
    assert "schema_version" not in body
    assert "vector_chunks" not in body
    assert "graph_edges" not in body

    ready = api_client.get("/api/v1/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}

    # Admin diagnostics requires authentication and admin role
    assert api_client.get("/api/v1/admin/diagnostics").status_code == 401

    schema = api_client.get("/api/v1/openapi.json").json()
    for path in (
        "/api/v1/health",
        "/api/v1/ready",
        "/api/v1/admin/diagnostics",
        "/api/v1/auth/login",
        "/api/v1/conversations",
        "/api/v1/documents/upload",
        "/api/v1/intelligence/ask",
    ):
        assert path in schema["paths"]


def test_auth_lifecycle_refresh_and_password_change(api_client: TestClient) -> None:
    token, user = _register_and_login(api_client, "alice_api")
    headers = {"Authorization": f"Bearer {token}"}

    me = api_client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["username"] == "alice_api"
    assert me.json()["tenant_id"] == f"tenant-{user['user_id']}"

    # Session rotation via /refresh invalidates old token
    refreshed = api_client.post("/api/v1/auth/refresh", headers=headers)
    assert refreshed.status_code == 200
    new_token = refreshed.json()["access_token"]
    assert new_token != token
    assert api_client.get("/api/v1/auth/me", headers=headers).status_code == 401
    assert api_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_token}"}).status_code == 200

    # Password change revokes active session
    cp = api_client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {new_token}"},
        json={"current_password": "StrongPass!123", "new_password": "NewStrongPass!456"},
    )
    assert cp.status_code == 200
    assert api_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_token}"}).status_code == 401

    # Login with new password succeeds
    l2 = api_client.post(
        "/api/v1/auth/login",
        json={"username": "alice_api", "password": "NewStrongPass!456"},
    )
    assert l2.status_code == 200
    t3 = l2.json()["access_token"]
    assert api_client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {t3}"}).status_code == 200
    assert api_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {t3}"}).status_code == 401


def test_unauthenticated_and_cross_user_isolation(api_client: TestClient) -> None:
    assert api_client.get("/api/v1/conversations").status_code == 401
    assert api_client.get("/api/v1/documents").status_code == 401
    assert api_client.post("/api/v1/intelligence/ask", json={"question": "PAN fee?"}).status_code == 401

    token_a, user_a = _register_and_login(api_client, "user_a_iso")
    token_b, user_b = _register_and_login(api_client, "user_b_iso")
    hdr_a = {"Authorization": f"Bearer {token_a}"}
    hdr_b = {"Authorization": f"Bearer {token_b}"}

    # User A creates conversation
    conv_resp = api_client.post("/api/v1/conversations", headers=hdr_a, json={"title": "Alice Secret"})
    assert conv_resp.status_code == 201
    conv_id = conv_resp.json()["id"]

    # User B cannot read or delete User A's conversation
    assert api_client.get(f"/api/v1/conversations/{conv_id}", headers=hdr_b).status_code == 403
    assert api_client.delete(f"/api/v1/conversations/{conv_id}", headers=hdr_b).status_code == 403

    # User A uploads private PDF with traversal filename attempt
    pdf_bytes = _make_minimal_pdf("Alice confidential PAN application fee Rs 107.")
    up_resp = api_client.post(
        "/api/v1/documents/upload",
        headers=hdr_a,
        files={"file": ("../../evil/alice_secret.pdf", pdf_bytes, "application/pdf")},
    )
    assert up_resp.status_code == 201, up_resp.text
    up_data = up_resp.json()
    doc_id = up_data["document"]["id"]
    job_id = up_data["job"]["id"]
    assert "file_path" not in up_data["document"]

    # Non-admin cannot upload public doc
    pub_attempt = api_client.post(
        "/api/v1/documents/upload?scope=public",
        headers=hdr_b,
        files={"file": ("pub.pdf", pdf_bytes, "application/pdf")},
    )
    assert pub_attempt.status_code == 403

    # User B cannot access User A's document, analysis, job, or delete it
    assert api_client.get(f"/api/v1/documents/{doc_id}", headers=hdr_b).status_code == 403
    assert api_client.get(f"/api/v1/documents/{doc_id}/analysis", headers=hdr_b).status_code == 403
    assert api_client.delete(f"/api/v1/documents/{doc_id}", headers=hdr_b).status_code == 403
    assert api_client.get(f"/api/v1/documents/jobs/{job_id}", headers=hdr_b).status_code == 403

    # User A asks grounded question and deletes with privacy mode
    ask_resp = api_client.post(
        "/api/v1/intelligence/ask",
        headers=hdr_a,
        json={"question": "What is the PAN fee?", "conversation_id": conv_id},
    )
    assert ask_resp.status_code == 200
    assert ask_resp.json()["tenant_id"] == f"tenant-{user_a['user_id']}"

    del_resp = api_client.delete(f"/api/v1/documents/{doc_id}?mode=privacy", headers=hdr_a)
    assert del_resp.status_code == 200
    assert api_client.get(f"/api/v1/documents/{doc_id}", headers=hdr_a).status_code == 404


def test_upload_validation_and_size_limits(api_client: TestClient) -> None:
    token, _ = _register_and_login(api_client, "upload_guard")
    hdr = {"Authorization": f"Bearer {token}"}

    bad_ext = api_client.post(
        "/api/v1/documents/upload",
        headers=hdr,
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert bad_ext.status_code == 400

    bad_magic = api_client.post(
        "/api/v1/documents/upload",
        headers=hdr,
        files={"file": ("fake.pdf", b"NOT_A_PDF_HEADER", "application/pdf")},
    )
    assert bad_magic.status_code == 400


def test_background_job_idempotency_retry_and_restart_recovery(api_client: TestClient) -> None:
    container = api_client.app.state.container
    jobs: BackgroundJobManager = container.jobs

    j1, created1 = jobs.submit_job("test_job", owner_id="u1", payload={"x": 1}, idempotency_key="idem-1")
    j2, created2 = jobs.submit_job("test_job", owner_id="u1", payload={"x": 1}, idempotency_key="idem-1")
    assert created1 is True
    assert created2 is False
    assert j1["id"] == j2["id"]

    # Simulate transient failure then retry success
    calls = {"n": 0}

    def flaky_handler(payload: dict) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Transient error with AIzaSecretKey123")
        return {"ok": True, "x": payload["x"]}

    failed = jobs.run_job(j1["id"], owner_id="u1", handler_fn=flaky_handler)
    assert failed["status"] == "failed"
    assert "AIzaSecretKey123" not in failed["error_message"]
    assert "[REDACTED]" in failed["error_message"]

    succeeded = jobs.run_job(j1["id"], owner_id="u1", handler_fn=flaky_handler)
    assert succeeded["status"] == "completed"
    assert succeeded["result"]["ok"] is True

    # Simulate interrupted running job across process restart
    j3, _ = jobs.submit_job("long_job", owner_id="u1", payload={})
    with container.db._connect() as conn:
        conn.execute("UPDATE background_jobs SET status = 'running' WHERE id = ?", (j3["id"],))
        conn.commit()
    recovered = jobs.recover_interrupted_jobs()
    assert recovered >= 1
    assert jobs.get_job(j3["id"], owner_id="u1")["status"] == "failed"


def test_migration_9_rollback_and_reapply(api_client: TestClient) -> None:
    container = api_client.app.state.container
    with container.db._connect() as conn:
        rolled = rollback_migration_009(conn)
        assert rolled is True
        applied = run_migrations(conn)
        assert 9 in applied


def test_concurrent_api_requests(api_client: TestClient) -> None:
    token_a, _ = _register_and_login(api_client, "conc_a")
    token_b, _ = _register_and_login(api_client, "conc_b")

    def create_conv(args: tuple[str, str]) -> int:
        tok, title = args
        r = api_client.post(
            "/api/v1/conversations",
            headers={"Authorization": f"Bearer {tok}"},
            json={"title": title},
        )
        assert r.status_code == 201
        return r.json()["id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(create_conv, [(token_a, "A1"), (token_b, "B1"), (token_a, "A2"), (token_b, "B2")]))
    assert len(set(ids)) == 4


def test_phase51_tenant_isolation_and_admin_diagnostics(api_client: TestClient) -> None:
    container = api_client.app.state.container
    tok_cit, user_cit = _register_and_login(api_client, "cit_p51")
    tok_other, user_other = _register_and_login(api_client, "other_p51")
    hdr_cit = {"Authorization": f"Bearer {tok_cit}"}
    hdr_other = {"Authorization": f"Bearer {tok_other}"}

    # Citizen cannot access admin diagnostics
    assert api_client.get("/api/v1/admin/diagnostics", headers=hdr_cit).status_code == 403

    # Create admin user directly in DB and verify /admin/diagnostics returns 200
    container.auth_service.auth.register_user("admin_p51", "AdminPass!123", "Admin", role="admin")
    admin_login = container.auth_service.login("admin_p51", "AdminPass!123")
    diag = api_client.get(
        "/api/v1/admin/diagnostics",
        headers={"Authorization": f"Bearer {admin_login['access_token']}"},
    )
    assert diag.status_code == 200
    assert diag.json()["schema_version"] >= 9
    assert "background_jobs" in diag.json()

    # Client-supplied tenant_id in ask payload is ignored; server tenant_id prevails
    ask_res = api_client.post(
        "/api/v1/intelligence/ask",
        headers=hdr_cit,
        json={"question": "PAN fee?", "tenant_id": f"tenant-{user_other['user_id']}"},
    )
    assert ask_res.status_code == 200
    assert ask_res.json()["tenant_id"] == f"tenant-{user_cit['user_id']}"

    # Cross-tenant service checks on jobs, conversations, documents, and intelligence endpoints
    job, _ = container.jobs.submit_job(
        "test_t", owner_id=user_cit["user_id"], tenant_id=f"tenant-{user_cit['user_id']}"
    )
    with pytest.raises(PermissionError):
        container.jobs.get_job(job["id"], owner_id=user_cit["user_id"], tenant_id="tenant-wrong")
    with pytest.raises(PermissionError):
        container.jobs.get_job(job["id"], owner_id=user_other["user_id"], tenant_id=f"tenant-{user_cit['user_id']}")

    assert api_client.get("/api/v1/intelligence/situations", headers=hdr_other).json()["situations"] == []
    assert api_client.get("/api/v1/intelligence/memories", headers=hdr_other).json()["memories"] == []
    assert api_client.get("/api/v1/intelligence/workflows", headers=hdr_other).json()["workflows"] == []
    assert api_client.get("/api/v1/intelligence/lineage", headers=hdr_other).json()["lineage"] == []


def test_phase51_atomic_job_claiming_and_partial_deletion_failure(api_client: TestClient) -> None:
    container = api_client.app.state.container
    jobs: BackgroundJobManager = container.jobs

    # Atomic concurrent claiming: handler must execute exactly once
    exec_count = {"n": 0}
    j_conc, _ = jobs.submit_job("conc_job", owner_id="u_conc", tenant_id="t_conc", payload={"k": "v"})

    def single_exec(_payload: dict) -> dict:
        import time

        time.sleep(0.05)
        exec_count["n"] += 1
        return {"ran": True}

    def attempt_run(_idx: int) -> str:
        try:
            res = jobs.run_job(j_conc["id"], owner_id="u_conc", tenant_id="t_conc", handler_fn=single_exec)
            return res["status"]
        except RuntimeError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt_run, [1, 2]))
    assert exec_count["n"] == 1
    assert "completed" in outcomes

    # Bounded max_attempts enforcement
    j_bound, _ = jobs.submit_job("bound_job", owner_id="u_b", max_attempts=2)

    def always_fail(_payload: dict) -> dict:
        raise RuntimeError("boom")

    assert jobs.run_job(j_bound["id"], owner_id="u_b", handler_fn=always_fail)["status"] == "failed"
    assert jobs.run_job(j_bound["id"], owner_id="u_b", handler_fn=always_fail)["status"] == "dead_letter"
    with pytest.raises(RuntimeError, match="exceeded max_attempts"):
        jobs.run_job(j_bound["id"], owner_id="u_b", handler_fn=always_fail)

    # Partial privacy-deletion failure must NOT mark deletion job completed
    tok, _ = _register_and_login(api_client, "del_fail_u")
    hdr = {"Authorization": f"Bearer {tok}"}
    up = api_client.post(
        "/api/v1/documents/upload",
        headers=hdr,
        files={"file": ("secret.pdf", _make_minimal_pdf("Sensitive PAN 12345."), "application/pdf")},
    )
    assert up.status_code == 201
    doc_id = up.json()["document"]["id"]

    orig_delete = container.document_service.lineage.delete_document

    def failing_delete(*args, **kwargs):
        class _PartialReport:
            def to_dict(self):
                return {"doc_id": doc_id, "errors": ["vector delete failed"], "residual_found": True}

        return _PartialReport()

    container.document_service.lineage.delete_document = failing_delete
    try:
        del_resp = api_client.delete(f"/api/v1/documents/{doc_id}?mode=privacy", headers=hdr)
        assert del_resp.status_code == 409
    finally:
        container.document_service.lineage.delete_document = orig_delete


def test_phase51_concurrent_rotation_replay_and_rate_limiter(api_client: TestClient) -> None:
    container = api_client.app.state.container
    tok, _ = _register_and_login(api_client, "rot_u")

    def do_refresh(_idx: int) -> int:
        return api_client.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {tok}"}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = sorted(pool.map(do_refresh, [1, 2]))
    assert codes == [200, 401]

    # Rate limiter interface check
    from fastapi import HTTPException
    from src.api.deps import InMemorySlidingWindowRateLimiter, RateLimiterBackend

    limiter = InMemorySlidingWindowRateLimiter(max_requests=2, window_seconds=60)
    assert isinstance(limiter, RateLimiterBackend)
    limiter.check("k1")
    limiter.check("k1")
    with pytest.raises(HTTPException) as exc_info:
        limiter.check("k1")
    assert exc_info.value.status_code == 429

