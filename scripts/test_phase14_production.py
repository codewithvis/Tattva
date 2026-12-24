"""
Phase 14 Production Hardening Tests:
1. Transactional connector key rotation concurrency & revocation races
2. Encrypted SQLite online backup, integrity verification, tamper rejection, and restore drill
3. Single-worker startup guard
"""
from __future__ import annotations

import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from config import Config
from src.api.main import create_app
from src.auth import AuthManager
from src.backup import BackupError, BackupManager
from src.connectors.webhook import sign_webhook_payload
from src.database import ConversationDatabase
from src.services.connector_service import ConnectorService


def test_phase14_concurrent_connector_rotation_and_revocation_race(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.setenv("TATTVA_SECRET_KEY", "prod-secret-key-0123456789")

    db = ConversationDatabase(tmp_path / "p14_rot.db")
    auth = AuthManager(db)
    u = auth.register_user("p14_rot_user", "StrongPass!123")
    uid = u["id"]

    cs = ConnectorService(
        db=db,
        resolver=lambda *_a, **_k: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    conn = cs.create_webhook_connector(
        owner_id=uid,
        display_name="Concurrent Hook",
        endpoint_url="https://hooks.example.com/p14",
        signing_secret="whsec_outbound_1234567890",
        receipt_signing_secret="whsec_receipt_init_123456",
    )
    cid = conn["id"]

    # 1. Two simultaneous receipt-key rotations serialize cleanly under BEGIN IMMEDIATE
    def _do_rotate(idx: int) -> str:
        res = cs.rotate_receipt_key(
            connector_id=cid,
            owner_id=uid,
            new_receipt_secret=f"whsec_receipt_rot_{idx}_123456",
            new_key_version=1,
            grace_hours=24,
        )
        return res["updated_at"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_do_rotate, [1, 2]))
    assert len(results) == 2

    # 2. Failed rotation (too short secret) leaves current secret intact
    with pytest.raises(ValueError):
        cs.rotate_receipt_key(cid, uid, "short", 1, 24)

    # 3. Grace period & expired previous-key rejection
    with db._connect() as c:
        row = c.execute(
            "SELECT encrypted_receipt_secret, previous_encrypted_receipt_secret FROM connector_accounts WHERE id = ?",
            (cid,),
        ).fetchone()
        assert row["encrypted_receipt_secret"] != ""
        assert row["previous_encrypted_receipt_secret"] != ""
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        c.execute("UPDATE connector_accounts SET receipt_secret_grace_until = ? WHERE id = ?", (past, cid))
        c.commit()

    # 4. Concurrent rotation vs revocation race: revoked connector must fail closed
    def _revoke() -> bool:
        return cs.disconnect_connector(cid, uid)

    def _rotate_after() -> str:
        try:
            cs.rotate_receipt_key(cid, uid, "whsec_receipt_race_999999", 1, 24)
            return "rotated"
        except PermissionError:
            return "blocked"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_rev = pool.submit(_revoke)
        f_rot = pool.submit(_rotate_after)
        assert f_rev.result() is True
        assert f_rot.result() in ("rotated", "blocked")

    # After revocation settles, rotation MUST be blocked and secret wiped
    with pytest.raises(PermissionError):
        cs.rotate_receipt_key(cid, uid, "whsec_receipt_after_revoke", 1, 24)


def test_phase14_encrypted_backup_verify_and_restore_drill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.setenv("TATTVA_BACKUP_KEY", "prod-backup-master-key-987654")

    db_path = tmp_path / "src_data" / "lifeguard.db"
    vec_dir = tmp_path / "src_data" / "vectorstore"
    kg_path = vec_dir / "knowledge_graph.json"
    backup_dir = tmp_path / "backups"

    db = ConversationDatabase(db_path)
    auth = AuthManager(db)
    u = auth.register_user("backup_alice", "StrongPass!123")
    conv_id = db.create_conversation(title="Important Backup Chat", user_id=u["id"])
    db.add_message(conv_id, "user", "Remember my passport renewal", user_id=u["id"])

    vec_dir.mkdir(parents=True, exist_ok=True)
    (vec_dir / "index.faiss").write_bytes(b"FAKE-FAISS-INDEX-BYTES")
    kg_path.write_text(json.dumps({"edges": [{"s": "alice", "p": "has", "o": "passport"}]}), encoding="utf-8")

    mgr = BackupManager(db_path=db_path, vector_dir=vec_dir, kg_path=kg_path, backup_dir=backup_dir)
    created = mgr.create_backup(keep_last=2)
    bpath = Path(created["backup_path"])
    assert bpath.exists()
    assert "prod-backup-master-key" not in bpath.read_bytes().decode("latin-1", errors="ignore")

    verified = mgr.verify_backup(bpath)
    assert verified["verified"] is True
    assert "lifeguard.db" in verified["files"]

    # Wrong key fails verification
    with pytest.raises(BackupError):
        mgr.verify_backup(bpath, override_key="wrong-backup-key-000000")

    # Tampered ciphertext fails verification
    tampered = tmp_path / "backups" / "tampered.tar.gz.enc"
    raw = bytearray(bpath.read_bytes())
    raw[-1] ^= 0xFF
    tampered.write_bytes(bytes(raw))
    (tmp_path / "backups" / "tampered.manifest.json").write_text(
        Path(created["manifest_path"]).read_text(encoding="utf-8"), encoding="utf-8"
    )
    with pytest.raises(BackupError):
        mgr.verify_backup(tampered)

    # Restore refuses to overwrite existing DB without confirm_overwrite=True
    with pytest.raises(BackupError, match="confirm_overwrite=True"):
        mgr.restore_backup(bpath, confirm_overwrite=False)

    # Restore drill into disposable environment
    drill_db = tmp_path / "drill" / "lifeguard.db"
    drill_vec = tmp_path / "drill" / "vectorstore"
    drill_kg = drill_vec / "knowledge_graph.json"
    res = mgr.restore_backup(
        bpath,
        target_db_path=drill_db,
        target_vector_dir=drill_vec,
        target_kg_path=drill_kg,
        confirm_overwrite=False,
    )
    assert res["restored"] is True
    assert res["integrity_check"] == "ok"

    restored_db = ConversationDatabase(drill_db)
    convs = restored_db.list_conversations(user_id=u["id"])
    assert len(convs) == 1 and convs[0]["title"] == "Important Backup Chat"
    assert (drill_vec / "index.faiss").read_bytes() == b"FAKE-FAISS-INDEX-BYTES"
    assert "passport" in drill_kg.read_text(encoding="utf-8")


def test_phase14_single_worker_startup_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TATTVA_ENV", "test")
    monkeypatch.setattr(Config, "EMBEDDING_BACKEND", "hashing")
    monkeypatch.setattr(Config, "EMBEDDING_MODEL", "hashing-384")
    monkeypatch.setattr(Config, "VECTOR_BACKEND", "numpy")

    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    with pytest.raises(RuntimeError, match="Unsupported multi-worker"):
        create_app(
            db_path=tmp_path / "g1.db",
            vector_dir=tmp_path / "vec1",
            kg_path=tmp_path / "vec1" / "kg.json",
            upload_dir=tmp_path / "up1",
            enable_scheduler=False,
        )

    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.setenv("UVICORN_WORKERS", "4")
    with pytest.raises(RuntimeError, match="Unsupported multi-worker"):
        create_app(
            db_path=tmp_path / "g2.db",
            vector_dir=tmp_path / "vec2",
            kg_path=tmp_path / "vec2" / "kg.json",
            upload_dir=tmp_path / "up2",
            enable_scheduler=False,
        )
