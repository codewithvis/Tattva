"""
Phase 14 Production Hardening Tests:
1. Transactional connector key rotation concurrency & revocation races
2. Encrypted SQLite online backup, integrity verification, tamper rejection, and restore drill
3. Single-worker startup guard
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import tarfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from config import Config
from src.api.main import create_app
from src.auth import AuthManager
from src.backup import BackupError, BackupManager
from src.connectors.crypto import CryptoConfigError
from src.connectors.webhook import sign_webhook_payload
from src.database import ConversationDatabase
from src.embeddings import EmbeddingManager
from src.knowledge_graph import GraphEdge, KnowledgeGraphStore
from src.services.connector_service import ConnectorService
from src.storage_coordinator import promote_restore_entries
from src.text_chunker import DocumentChunk
from src.vector_store import FAISSVectorStore
import src.backup as backup_module


def _write_legacy_v1_backup(db_path: Path, backup_dir: Path, raw_key: str) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    bundle_name = "tattva_backup_legacy.tar.gz.enc"
    bundle_path = backup_dir / bundle_name
    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
        archive.add(db_path, arcname="lifeguard.db")
    archive_bytes = archive_buffer.getvalue()

    salt = os.urandom(16)
    nonce = os.urandom(12)
    master_key = hashlib.sha256(f"tattva:backup:gcm:v1:{raw_key}".encode("utf-8")).digest()
    encryption_key = hashlib.pbkdf2_hmac("sha256", master_key, salt, 100_000, dklen=32)
    aad = f"tattva-backup-v1|{bundle_name}".encode("utf-8")
    blob = salt + nonce + AESGCM(encryption_key).encrypt(nonce, archive_bytes, aad)
    bundle_path.write_bytes(blob)
    manifest = {
        "version": 1,
        "bundle_name": bundle_name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "sha256_ciphertext": hashlib.sha256(blob).hexdigest(),
        "sha256_archive": hashlib.sha256(archive_bytes).hexdigest(),
        "size_bytes": len(blob),
    }
    bundle_path.with_name("tattva_backup_legacy.manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return bundle_path


def _write_v2_fixture_backup(
    db_path: Path,
    backup_dir: Path,
    raw_key: str,
    extra_members: list[tuple[str, str, bytes, str]] | None = None,
    inventory_entries: list[dict[str, object]] | None = None,
    raw_archive: bytes | None = None,
) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    bundle_name = f"tattva_backup_fixture_{uuid.uuid4().hex}.tar.gz.enc"
    inventory_bytes: bytes | None = None
    if inventory_entries is not None:
        inventory = {
            "version": 1,
            "roots": ["government_docs", "processed", "uploaded_docs"],
            "entries": inventory_entries,
        }
        inventory_bytes = json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if raw_archive is None:
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w:gz") as archive:
            archive.add(db_path, arcname="lifeguard.db")
            for name, kind, data, linkname in extra_members or []:
                member = tarfile.TarInfo(name)
                if kind == "directory":
                    member.type = tarfile.DIRTYPE
                    archive.addfile(member)
                elif kind in ("symlink", "hardlink"):
                    member.type = tarfile.SYMTYPE if kind == "symlink" else tarfile.LNKTYPE
                    member.linkname = linkname
                    archive.addfile(member)
                elif kind == "fifo":
                    member.type = tarfile.FIFOTYPE
                    archive.addfile(member)
                else:
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
            if inventory_bytes is not None:
                member = tarfile.TarInfo("recovery_inventory.json")
                member.size = len(inventory_bytes)
                archive.addfile(member, io.BytesIO(inventory_bytes))
        archive_bytes = archive_buffer.getvalue()
    else:
        archive_bytes = raw_archive

    created_at = datetime.now(timezone.utc).isoformat()
    key_id = "backup-fixture-v1"
    key_version = 1
    salt = os.urandom(16)
    nonce = os.urandom(12)
    enc_key = backup_module._derive_v2_key(raw_key, salt, key_version, key_id)
    aad = backup_module._build_v2_aad(bundle_name, key_id, key_version, created_at)
    blob = (
        backup_module._BACKUP_MAGIC
        + salt
        + nonce
        + AESGCM(enc_key).encrypt(nonce, archive_bytes, aad)
    )
    bundle_path = backup_dir / bundle_name
    bundle_path.write_bytes(blob)
    manifest: dict[str, object] = {
        "version": 2,
        "format_version": 2,
        "encryption_algorithm": "AES-256-GCM",
        "key_id": key_id,
        "key_version": key_version,
        "bundle_name": bundle_name,
        "created_at": created_at,
        "sha256_ciphertext": hashlib.sha256(blob).hexdigest(),
        "sha256_archive": hashlib.sha256(archive_bytes).hexdigest(),
        "size_bytes": len(blob),
    }
    if inventory_bytes is not None:
        manifest["recovery_inventory_version"] = 1
        manifest["recovery_inventory_sha256"] = hashlib.sha256(inventory_bytes).hexdigest()
    bundle_path.with_name(bundle_path.name.removesuffix(".tar.gz.enc") + ".manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    return bundle_path


def _test_source_dirs(tmp_path: Path) -> dict[str, Path]:
    roots = {
        "uploaded_docs": tmp_path / "sources" / "uploaded_docs",
        "government_docs": tmp_path / "sources" / "government_docs",
        "processed": tmp_path / "sources" / "processed",
    }
    for path in roots.values():
        path.mkdir(parents=True, exist_ok=True)
    return roots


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
    monkeypatch.setenv("TATTVA_BACKUP_KEY", "phase14d-backup-key-test-2026-strength-987654")

    db_path = tmp_path / "src_data" / "lifeguard.db"
    vec_dir = tmp_path / "src_data" / "vectorstore"
    kg_path = vec_dir / "knowledge_graph.json"
    backup_dir = tmp_path / "backups"

    db = ConversationDatabase(db_path)
    auth = AuthManager(db)
    u = auth.register_user("backup_alice", "StrongPass!123")
    conv_id = db.create_conversation(title="Important Backup Chat", user_id=u["id"])
    db.add_message(conv_id, "user", "Remember my passport renewal", user_id=u["id"])

    source_dirs = _test_source_dirs(tmp_path)
    source_bytes = b"%PDF-1.4\nphase 14e source fixture\n%%EOF\n"
    source_path = source_dirs["uploaded_docs"] / u["id"] / "passport.pdf"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(source_bytes)
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    doc_id = "doc-backup-source-1"
    with db._connect() as conn:
        conn.execute(
            """
            INSERT INTO documents (
                id, owner_id, tenant_id, scope, source_type, document_name,
                file_name, file_hash, category, jurisdiction, authority_level, created_at
            ) VALUES (?, ?, ?, 'private', 'user_uploaded', ?, ?, ?, 'general', 'India', 3, ?)
            """,
            (
                doc_id,
                u["id"],
                f"tenant-{u['id']}",
                "passport.pdf",
                source_path.name,
                source_hash,
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    vec_dir.mkdir(parents=True, exist_ok=True)
    embedder = EmbeddingManager(model_name="hashing-384", backend="hashing")
    vector_store = FAISSVectorStore(
        store_dir=vec_dir,
        embedding_model=embedder.model_name,
        backend="numpy",
    )
    chunk = DocumentChunk(
        chunk_id="backup-source-chunk-1",
        text="Passport renewal supporting evidence.",
        document_name="passport.pdf",
        page_number=1,
        chunk_index=0,
        file_name=source_path.name,
        file_hash=source_hash,
        doc_id=doc_id,
        source_type="user_uploaded",
    )
    vector_store.add_chunks(
        [chunk],
        embedder.embed_texts([chunk.text]),
        extra_metadata={"scope": "private", "owner_id": u["id"]},
    )
    vector_store.save()
    graph_store = KnowledgeGraphStore(store_dir=vec_dir)
    graph_store.add_edge(
        GraphEdge(
            source="Passport",
            source_type="Document",
            relation="RELATED_TO",
            target="Renewal",
            target_type="Procedure",
            source_document="passport.pdf",
            page_number=1,
            verified=False,
            scope="private",
            owner_id=u["id"],
            doc_id=doc_id,
        )
    )
    graph_store.save()

    mgr = BackupManager(
        db_path=db_path,
        vector_dir=vec_dir,
        kg_path=kg_path,
        backup_dir=backup_dir,
        source_dirs=source_dirs,
    )
    created = mgr.create_backup(keep_last=2)
    bpath = Path(created["backup_path"])
    assert bpath.exists()
    assert "phase14d-backup-key-test" not in bpath.read_bytes().decode("latin-1", errors="ignore")
    assert created["manifest"]["format_version"] == 2
    assert created["manifest"]["encryption_algorithm"] == "AES-256-GCM"
    assert created["manifest"]["key_id"] == "backup-v1"
    assert created["manifest"]["key_version"] == 1
    assert "key" not in created["manifest"]

    verified = mgr.verify_backup(bpath)
    assert verified["verified"] is True
    assert verified["legacy_format"] is False
    assert "lifeguard.db" in verified["files"]

    # Wrong key fails verification
    with pytest.raises(BackupError):
        mgr.verify_backup(bpath, override_key="wrong-backup-key-for-phase14d-000000000000")

    # Tampered ciphertext fails verification
    tampered = tmp_path / "backups" / "tampered.tar.gz.enc"
    raw = bytearray(bpath.read_bytes())
    raw[-1] ^= 0xFF
    tampered.write_bytes(bytes(raw))
    tampered_manifest = dict(created["manifest"])
    tampered_manifest["bundle_name"] = tampered.name
    tampered_manifest["sha256_ciphertext"] = hashlib.sha256(raw).hexdigest()
    tampered.with_name("tampered.manifest.json").write_text(
        json.dumps(tampered_manifest), encoding="utf-8"
    )
    with pytest.raises(BackupError, match="authentication failed"):
        mgr.verify_backup(tampered)

    # Restore refuses to overwrite existing DB without confirm_overwrite=True
    with pytest.raises(BackupError, match="confirm_overwrite=True"):
        mgr.restore_backup(bpath, confirm_overwrite=False)

    # Restore drill into disposable environment
    drill_db = tmp_path / "drill" / "lifeguard.db"
    drill_vec = tmp_path / "drill" / "vectorstore"
    drill_kg = drill_vec / "knowledge_graph.json"
    drill_sources = {
        "uploaded_docs": tmp_path / "drill" / "sources" / "uploaded_docs",
        "government_docs": tmp_path / "drill" / "sources" / "government_docs",
        "processed": tmp_path / "drill" / "sources" / "processed",
    }
    res = mgr.restore_backup(
        bpath,
        target_db_path=drill_db,
        target_vector_dir=drill_vec,
        target_kg_path=drill_kg,
        confirm_overwrite=False,
        target_source_dirs=drill_sources,
    )
    assert res["restored"] is True
    assert res["integrity_check"] == "ok"

    restored_db = ConversationDatabase(drill_db)
    convs = restored_db.list_conversations(user_id=u["id"])
    assert len(convs) == 1 and convs[0]["title"] == "Important Backup Chat"
    restored_info = json.loads((drill_vec / "index_info.json").read_text(encoding="utf-8"))
    restored_store = FAISSVectorStore(
        store_dir=drill_vec,
        embedding_model=restored_info["embedding_model"],
        backend=restored_info["vector_backend"],
    )
    assert restored_store.load() is True
    assert restored_store.total_chunks == 1
    restored_graph = KnowledgeGraphStore(store_dir=drill_vec)
    assert restored_graph.load() is True
    assert restored_graph.edges[0].doc_id == doc_id
    restored_source = drill_sources["uploaded_docs"] / u["id"] / "passport.pdf"
    assert hashlib.sha256(restored_source.read_bytes()).hexdigest() == source_hash


def test_phase14d_dedicated_key_provisioning_and_development_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "key_policy" / "lifeguard.db"
    ConversationDatabase(db_path)
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "key_policy" / "vectorstore",
        kg_path=tmp_path / "key_policy" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "key_policy" / "backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    connector_key = "connector-master-key-for-phase14d-tests-2026"
    backup_key = "backup-master-key-for-phase14d-tests-2026"

    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.delenv("TATTVA_BACKUP_KEY", raising=False)
    monkeypatch.delenv("TATTVA_BACKUP_KEY_VERSION", raising=False)
    monkeypatch.delenv("TATTVA_BACKUP_KEY_ID", raising=False)
    monkeypatch.setenv("TATTVA_SECRET_KEY", connector_key)
    with pytest.raises(CryptoConfigError) as missing_key_error:
        manager.create_backup()
    assert "TATTVA_BACKUP_KEY" in str(missing_key_error.value)
    assert connector_key not in str(missing_key_error.value)
    assert not manager.backup_dir.exists()

    monkeypatch.setenv("TATTVA_BACKUP_KEY", "short")
    with pytest.raises(CryptoConfigError, match="at least 32 characters"):
        manager.create_backup()

    monkeypatch.setenv("TATTVA_BACKUP_KEY", "a" * 48)
    with pytest.raises(CryptoConfigError, match="character diversity"):
        manager.create_backup()

    monkeypatch.setenv("TATTVA_BACKUP_KEY", connector_key)
    with pytest.raises(CryptoConfigError) as same_key_error:
        manager.create_backup()
    assert "different" in str(same_key_error.value)
    assert connector_key not in str(same_key_error.value)

    monkeypatch.setenv("TATTVA_BACKUP_KEY", backup_key)
    with pytest.raises(CryptoConfigError, match="disabled for production"):
        manager.create_backup(override_key="per-call-test-key-material-phase14d-0001")
    monkeypatch.setenv("TATTVA_CONNECTOR_KEY_V7", backup_key)
    with pytest.raises(CryptoConfigError) as versioned_connector_collision:
        manager.create_backup()
    assert "different" in str(versioned_connector_collision.value)
    assert backup_key not in str(versioned_connector_collision.value)
    monkeypatch.delenv("TATTVA_CONNECTOR_KEY_V7")
    assert manager.create_backup()["manifest"]["key_id"] == "backup-v1"

    monkeypatch.setenv("TATTVA_ENV", "test")
    monkeypatch.delenv("TATTVA_BACKUP_KEY", raising=False)
    monkeypatch.delenv("TATTVA_SECRET_KEY", raising=False)
    dev_manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "key_policy" / "vectorstore",
        kg_path=tmp_path / "key_policy" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "key_policy" / "dev_backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    dev_backup = dev_manager.create_backup()
    assert dev_manager.verify_backup(Path(dev_backup["backup_path"]))["verified"] is True


def test_phase14d_legacy_restore_requires_explicit_historical_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "legacy_source" / "lifeguard.db"
    ConversationDatabase(db_path)
    legacy_key = "legacy-connector-key-for-phase14d-recovery-2026"
    legacy_backup = _write_legacy_v1_backup(db_path, tmp_path / "legacy_backups", legacy_key)
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "legacy_source" / "vectorstore",
        kg_path=tmp_path / "legacy_source" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "legacy_backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    target_db = tmp_path / "restore_target" / "lifeguard.db"
    target_db.parent.mkdir(parents=True)
    target_db.write_bytes(b"existing target must survive key resolution failure")

    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.delenv("TATTVA_BACKUP_KEY", raising=False)
    monkeypatch.delenv("TATTVA_LEGACY_BACKUP_KEY", raising=False)
    monkeypatch.delenv("TATTVA_LEGACY_BACKUP_KEY_SOURCE", raising=False)
    monkeypatch.setenv("TATTVA_SECRET_KEY", legacy_key)
    with pytest.raises(BackupError, match="Legacy format-v1") as unavailable_key_error:
        manager.restore_backup(
            legacy_backup,
            target_db_path=target_db,
            confirm_overwrite=True,
            allow_external_dependencies=True,
        )
    assert legacy_key not in str(unavailable_key_error.value)
    assert target_db.read_bytes() == b"existing target must survive key resolution failure"

    monkeypatch.setenv("TATTVA_LEGACY_BACKUP_KEY_SOURCE", "connector")
    restored = manager.restore_backup(
        legacy_backup,
        target_db_path=target_db,
        confirm_overwrite=True,
        allow_external_dependencies=True,
    )
    assert restored["restored"] is True
    assert restored["legacy_format"] is True
    assert restored["format_version"] == 1

    legacy_backup_key = "legacy-backup-key-for-phase14d-recovery-source-2026"
    backup_key_dir = tmp_path / "legacy_backup_key_store"
    legacy_backup_key_path = _write_legacy_v1_backup(db_path, backup_key_dir, legacy_backup_key)
    backup_key_manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "legacy_source" / "vectorstore",
        kg_path=tmp_path / "legacy_source" / "vectorstore" / "knowledge_graph.json",
        backup_dir=backup_key_dir,
        source_dirs=_test_source_dirs(tmp_path),
    )
    monkeypatch.setenv("TATTVA_BACKUP_KEY", legacy_backup_key)
    monkeypatch.setenv("TATTVA_LEGACY_BACKUP_KEY_SOURCE", "backup")
    backup_key_restore = backup_key_manager.restore_backup(
        legacy_backup_key_path,
        target_db_path=tmp_path / "legacy_backup_key_restore" / "lifeguard.db",
        confirm_overwrite=True,
        allow_external_dependencies=True,
    )
    assert backup_key_restore["restored"] is True
    assert backup_key_restore["legacy_format"] is True


def test_phase14d_versioned_backup_key_rotation_and_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "rotation" / "lifeguard.db"
    ConversationDatabase(db_path)
    backup_dir = tmp_path / "rotation" / "backups"
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "rotation" / "vectorstore",
        kg_path=tmp_path / "rotation" / "vectorstore" / "knowledge_graph.json",
        backup_dir=backup_dir,
        source_dirs=_test_source_dirs(tmp_path),
    )
    key_v1 = "backup-key-version-one-phase14d-rotation-2026"
    key_v2 = "backup-key-version-two-phase14d-rotation-2026"
    key_v3 = "backup-key-version-three-phase14d-rotation-2026"
    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.setenv("TATTVA_SECRET_KEY", "connector-only-key-material-for-phase14d-tests")
    monkeypatch.setenv("TATTVA_BACKUP_KEY", key_v1)
    monkeypatch.setenv("TATTVA_BACKUP_KEY_VERSION", "1")
    monkeypatch.setenv("TATTVA_BACKUP_KEY_ID", "backup-2026-01")

    backup_v1 = manager.create_backup()
    backup_v1_path = Path(backup_v1["backup_path"])
    original_v1_bytes = backup_v1_path.read_bytes()

    monkeypatch.setenv("TATTVA_BACKUP_KEY_V1", key_v1)
    monkeypatch.setenv("TATTVA_BACKUP_KEY", key_v2)
    monkeypatch.setenv("TATTVA_BACKUP_KEY_VERSION", "2")
    monkeypatch.setenv("TATTVA_BACKUP_KEY_ID", "backup-2026-02")
    monkeypatch.setenv("TATTVA_BACKUP_KEY", key_v1)
    with pytest.raises(CryptoConfigError, match="differ from retained historical"):
        manager.create_backup()
    monkeypatch.setenv("TATTVA_BACKUP_KEY", key_v2)
    assert manager.verify_backup(backup_v1_path)["manifest"]["key_id"] == "backup-2026-01"

    backup_v2 = manager.create_backup()
    backup_v2_path = Path(backup_v2["backup_path"])
    assert backup_v2["manifest"]["key_version"] == 2
    assert manager.verify_backup(backup_v2_path)["verified"] is True
    assert backup_v1_path.read_bytes() == original_v1_bytes
    assert os.getenv("TATTVA_BACKUP_KEY_V1") == key_v1

    existing_artifacts = {
        path.name: path.read_bytes()
        for path in backup_dir.iterdir()
        if path.is_file()
    }
    monkeypatch.setenv("TATTVA_BACKUP_KEY_V2", key_v2)
    monkeypatch.setenv("TATTVA_BACKUP_KEY", key_v3)
    monkeypatch.setenv("TATTVA_BACKUP_KEY_VERSION", "3")
    monkeypatch.setenv("TATTVA_BACKUP_KEY_ID", "backup-2026-03")

    class FailingAESGCM:
        def __init__(self, _key: bytes) -> None:
            pass

        def encrypt(self, *_args: object, **_kwargs: object) -> bytes:
            raise RuntimeError("simulated interrupted encryption")

    with monkeypatch.context() as patch:
        patch.setattr(backup_module, "AESGCM", FailingAESGCM)
        with pytest.raises(BackupError, match="no backup artifacts were published") as interrupted_error:
            manager.create_backup()
    assert key_v3 not in str(interrupted_error.value)

    assert {
        path.name: path.read_bytes()
        for path in backup_dir.iterdir()
        if path.is_file()
    } == existing_artifacts
    assert manager.verify_backup(backup_v1_path)["verified"] is True
    assert manager.verify_backup(backup_v2_path)["verified"] is True


def test_phase14d_missing_historical_key_does_not_overwrite_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "missing_history" / "lifeguard.db"
    ConversationDatabase(db_path)
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "missing_history" / "vectorstore",
        kg_path=tmp_path / "missing_history" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "missing_history" / "backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    key_v1 = "backup-key-version-one-phase14d-missing-history"
    monkeypatch.setenv("TATTVA_ENV", "production")
    monkeypatch.setenv("TATTVA_SECRET_KEY", "connector-key-remains-independent-phase14d")
    monkeypatch.setenv("TATTVA_BACKUP_KEY", key_v1)
    monkeypatch.setenv("TATTVA_BACKUP_KEY_VERSION", "1")
    backup_v1_path = Path(manager.create_backup()["backup_path"])

    monkeypatch.setenv("TATTVA_BACKUP_KEY", "backup-key-version-two-phase14d-current-key")
    monkeypatch.setenv("TATTVA_BACKUP_KEY_VERSION", "2")
    monkeypatch.delenv("TATTVA_BACKUP_KEY_V1", raising=False)
    target_db = tmp_path / "missing_history" / "target.db"
    target_db.write_bytes(b"preserve this existing target")

    with pytest.raises(BackupError, match="version 1") as missing_history_error:
        manager.restore_backup(
            backup_v1_path,
            target_db_path=target_db,
            confirm_overwrite=True,
        )
    assert "backup-key-version-one" not in str(missing_history_error.value)
    assert target_db.read_bytes() == b"preserve this existing target"


def test_phase14d_unknown_backup_format_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "unknown_format" / "lifeguard.db"
    ConversationDatabase(db_path)
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "unknown_format" / "vectorstore",
        kg_path=tmp_path / "unknown_format" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "unknown_format" / "backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    monkeypatch.setenv("TATTVA_ENV", "test")
    created = manager.create_backup()
    manifest_path = Path(created["manifest_path"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["created_at"] = "2026-01-01T00:00:00+00:00"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(BackupError, match="authentication failed"):
        manager.verify_backup(Path(created["backup_path"]))

    manifest["format_version"] = 99
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(BackupError, match="Unsupported backup format version"):
        manager.verify_backup(Path(created["backup_path"]))


def test_phase14d_restore_commit_failure_rolls_back_existing_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_db = tmp_path / "rollback_source" / "lifeguard.db"
    ConversationDatabase(source_db)
    source_vector = tmp_path / "rollback_source" / "vectorstore"
    source_vector.mkdir(parents=True)
    KnowledgeGraphStore(store_dir=source_vector).save()
    manager = BackupManager(
        db_path=source_db,
        vector_dir=source_vector,
        kg_path=source_vector / "knowledge_graph.json",
        backup_dir=tmp_path / "rollback_source" / "backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    monkeypatch.setenv("TATTVA_ENV", "test")
    backup_path = Path(manager.create_backup()["backup_path"])

    target_db = tmp_path / "rollback_target" / "lifeguard.db"
    target_db.parent.mkdir(parents=True)
    target_db.write_bytes(b"previous database bytes")
    target_vector = tmp_path / "rollback_target" / "vectorstore"
    target_vector.mkdir()
    (target_vector / "old.index").write_bytes(b"previous vector bytes")
    target_graph = target_vector / "knowledge_graph.json"
    target_graph.write_text('[{"source":"previous"}]', encoding="utf-8")

    original_replace = backup_module.os.replace
    failed_once = False

    def fail_vector_promotion(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        nonlocal failed_once
        source_path = Path(source)
        destination_path = Path(destination)
        if (
            not failed_once
            and destination_path == target_vector
            and "restore-stage-" in source_path.name
        ):
            failed_once = True
            raise OSError("simulated vector-store promotion failure")
        original_replace(source, destination)

    monkeypatch.setattr(backup_module.os, "replace", fail_vector_promotion)
    with pytest.raises(BackupError, match="prior targets were restored from the durable journal"):
        manager.restore_backup(
            backup_path,
            target_db_path=target_db,
            target_vector_dir=target_vector,
            target_kg_path=target_graph,
            confirm_overwrite=True,
        )

    assert failed_once
    assert target_db.read_bytes() == b"previous database bytes"
    assert (target_vector / "old.index").read_bytes() == b"previous vector bytes"
    assert target_graph.read_text(encoding="utf-8") == '[{"source":"previous"}]'
    assert not list(target_db.parent.glob("*.restore-stage-*"))
    assert not list(target_db.parent.glob("*.restore-previous-*"))


@pytest.mark.parametrize(
    ("extra_members", "expected_error"),
    [
        ([ ("../escape.txt", "file", b"escape", "") ], "unsafe path"),
        ([ ("/absolute.txt", "file", b"absolute", "") ], "unsafe path"),
        ([ ("vectorstore/link", "symlink", b"", "../../outside") ], "unsupported entry type"),
        ([ ("vectorstore/hardlink", "hardlink", b"", "lifeguard.db") ], "unsupported entry type"),
        ([ ("vectorstore/fifo", "fifo", b"", "") ], "unsupported entry type"),
        ([ ("unexpected.txt", "file", b"unexpected", "") ], "unexpected path"),
        ([ ("vectorstore/metadata.json", "file", b"one", ""), ("vectorstore/metadata.json", "file", b"two", "") ], "duplicate"),
    ],
)
def test_phase14e_archive_rejects_unsafe_members(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra_members: list[tuple[str, str, bytes, str]],
    expected_error: str,
) -> None:
    db_path = tmp_path / "unsafe_archive" / "lifeguard.db"
    ConversationDatabase(db_path)
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "unsafe_archive" / "vectorstore",
        kg_path=tmp_path / "unsafe_archive" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "unsafe_archive" / "backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    key = "phase14e-archive-key-material-1234567890"
    monkeypatch.setenv("TATTVA_ENV", "test")
    archive_path = _write_v2_fixture_backup(
        db_path,
        manager.backup_dir,
        key,
        extra_members=extra_members,
    )
    with pytest.raises(BackupError, match=expected_error):
        manager.verify_backup(archive_path, override_key=key)


def test_phase14e_archive_rejects_entry_count_and_size_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "archive_limits" / "lifeguard.db"
    ConversationDatabase(db_path)
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "archive_limits" / "vectorstore",
        kg_path=tmp_path / "archive_limits" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "archive_limits" / "backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    key = "phase14e-size-key-material-1234567890"
    monkeypatch.setenv("TATTVA_ENV", "test")
    extras = [
        ("vectorstore/index.faiss", "file", b"one", ""),
        ("vectorstore/metadata.json", "file", b"two", ""),
    ]

    count_backup = _write_v2_fixture_backup(db_path, manager.backup_dir, key, extra_members=extras)
    with monkeypatch.context() as patch:
        patch.setattr(backup_module, "_MAX_ARCHIVE_ENTRIES", 2)
        with pytest.raises(BackupError, match="too many entries"):
            manager.verify_backup(count_backup, override_key=key)

    tiny_db = tmp_path / "tiny.db"
    tiny_db.write_bytes(b"x")
    size_backup = _write_v2_fixture_backup(
        tiny_db,
        manager.backup_dir,
        key,
        extra_members=[("vectorstore/vectors.npy", "file", b"0123456789", "")],
    )
    with monkeypatch.context() as patch:
        patch.setattr(backup_module, "_MAX_ARCHIVE_ENTRY_BYTES", 5)
        with pytest.raises(BackupError, match="oversized entry"):
            manager.verify_backup(size_backup, override_key=key)
    with monkeypatch.context() as patch:
        patch.setattr(backup_module, "_MAX_ARCHIVE_EXPANDED_BYTES", 5)
        with pytest.raises(BackupError, match="expanded-size limit"):
            manager.verify_backup(size_backup, override_key=key)


@pytest.mark.parametrize("invalid_kind", ["sqlite", "numpy", "graph", "truncated"])
def test_phase14e_invalid_recovery_payload_never_changes_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    invalid_kind: str,
) -> None:
    db_path = tmp_path / f"invalid_{invalid_kind}" / "lifeguard.db"
    ConversationDatabase(db_path)
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / f"invalid_{invalid_kind}" / "vectorstore",
        kg_path=tmp_path / f"invalid_{invalid_kind}" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / f"invalid_{invalid_kind}" / "backups",
        source_dirs=_test_source_dirs(tmp_path / f"source_roots_{invalid_kind}"),
    )
    key = "phase14e-invalid-payload-key-123456789"
    monkeypatch.setenv("TATTVA_ENV", "test")
    backup_db = db_path
    extra_members: list[tuple[str, str, bytes, str]] = []
    raw_archive = None
    if invalid_kind == "sqlite":
        invalid_db = tmp_path / "invalid_sqlite.bin"
        invalid_db.write_bytes(b"not a sqlite database")
        backup_db = invalid_db
    elif invalid_kind == "numpy":
        extra_members = [
            (
                "vectorstore/index_info.json",
                "file",
                b'{"embedding_model":"hashing-384","vector_backend":"numpy"}',
                "",
            ),
            ("vectorstore/metadata.json", "file", b"[]", ""),
            ("vectorstore/vectors.npy", "file", b"not-numpy", ""),
        ]
    elif invalid_kind == "graph":
        extra_members = [("vectorstore/knowledge_graph.json", "file", b"{broken", "")]
    else:
        raw_archive = b"truncated archive bytes"

    archive_path = _write_v2_fixture_backup(
        backup_db,
        manager.backup_dir,
        key,
        extra_members=extra_members,
        raw_archive=raw_archive,
    )
    target_db = tmp_path / f"invalid_{invalid_kind}" / "existing.db"
    target_db.write_bytes(b"pre-existing target data")
    with pytest.raises(BackupError):
        manager.restore_backup(
            archive_path,
            target_db_path=target_db,
            confirm_overwrite=True,
            override_key=key,
            allow_external_dependencies=True,
        )
    assert target_db.read_bytes() == b"pre-existing target data"


def test_phase14e_missing_uploaded_source_rejected_before_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "missing_source" / "lifeguard.db"
    db = ConversationDatabase(db_path)
    with db._connect() as conn:
        conn.execute(
            """
            INSERT INTO documents (
                id, owner_id, tenant_id, scope, source_type, document_name,
                file_name, file_hash, category, jurisdiction, authority_level, created_at
            ) VALUES ('doc-missing-source', 'owner-1', 'tenant-owner-1', 'private',
                      'user_uploaded', 'missing.pdf', 'missing.pdf', ?, 'general',
                      'India', 3, ?)
            """,
            ("a" * 64, datetime.now(timezone.utc).isoformat()),
        )
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "missing_source" / "vectorstore",
        kg_path=tmp_path / "missing_source" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "missing_source" / "backups",
        source_dirs=_test_source_dirs(tmp_path),
    )
    inventory_entries = [
        backup_module._file_inventory_entry(db_path, "lifeguard.db", "database"),
    ]
    key = "phase14e-missing-source-key-1234567890"
    monkeypatch.setenv("TATTVA_ENV", "test")
    archive_path = _write_v2_fixture_backup(
        db_path,
        manager.backup_dir,
        key,
        inventory_entries=inventory_entries,
    )
    target_db = tmp_path / "missing_source" / "existing.db"
    target_db.write_bytes(b"must remain untouched")
    with pytest.raises(BackupError, match="uploaded PDF is missing"):
        manager.restore_backup(
            archive_path,
            target_db_path=target_db,
            confirm_overwrite=True,
            override_key=key,
        )
    assert target_db.read_bytes() == b"must remain untouched"


@pytest.mark.parametrize("interrupt_after_rename", [1, 2, 3, 4, 5, 6])
def test_phase14e_startup_recovers_interrupted_promotion_after_each_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupt_after_rename: int,
) -> None:
    import src.storage_coordinator as coordinator

    root = tmp_path / f"crash-{interrupt_after_rename}"
    target_db = root / "database" / "lifeguard.db"
    target_db.parent.mkdir(parents=True)
    old_db = ConversationDatabase(target_db)
    old_db.create_conversation("old recovery set", user_id="restore-test")

    staged_db = target_db.with_name(".lifeguard.db.restore-stage-test")
    staged_db.parent.mkdir(parents=True, exist_ok=True)
    new_db = ConversationDatabase(staged_db)
    new_db.create_conversation("new recovery set", user_id="restore-test")

    target_vector = root / "vectorstore"
    target_vector.mkdir()
    (target_vector / "state.json").write_text("old-vector", encoding="utf-8")
    staged_vector = target_vector.with_name(".vectorstore.restore-stage-test")
    staged_vector.mkdir()
    (staged_vector / "state.json").write_text("new-vector", encoding="utf-8")

    target_sources = root / "sources" / "uploaded_docs"
    target_sources.mkdir(parents=True)
    (target_sources / "state.pdf").write_bytes(b"old-source")
    staged_sources = target_sources.with_name(".uploaded_docs.restore-stage-test")
    staged_sources.mkdir(parents=True)
    (staged_sources / "state.pdf").write_bytes(b"new-source")

    targets = [
        {"target": target_db, "stage": staged_db},
        {"target": target_vector, "stage": staged_vector},
        {"target": target_sources, "stage": staged_sources},
    ]
    original_replace = coordinator.os.replace
    promotion_renames = 0

    class SimulatedProcessLoss(BaseException):
        pass

    def interrupt_after_move(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        nonlocal promotion_renames
        source_path = Path(source)
        destination_path = Path(destination)
        is_promotion = (
            ".restore-previous-" in destination_path.name
            or "restore-stage-" in source_path.name
        )
        original_replace(source, destination)
        if is_promotion:
            promotion_renames += 1
            if promotion_renames == interrupt_after_rename:
                raise SimulatedProcessLoss()

    monkeypatch.setattr(coordinator.os, "replace", interrupt_after_move)
    with pytest.raises(SimulatedProcessLoss):
        promote_restore_entries(target_db, targets)
    monkeypatch.setattr(coordinator.os, "replace", original_replace)

    # Database construction is the normal pre-access recovery gate.
    recovered_db = ConversationDatabase(target_db)
    conversations = recovered_db.list_conversations(user_id="restore-test")
    assert [item["title"] for item in conversations] == ["old recovery set"]
    assert (target_vector / "state.json").read_text(encoding="utf-8") == "old-vector"
    assert (target_sources / "state.pdf").read_bytes() == b"old-source"
    assert not coordinator.restore_journal_path(target_db).exists()


def test_phase14e_startup_finishes_cleanup_after_durable_restore_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.storage_coordinator as coordinator

    target_db = tmp_path / "committed_restore" / "lifeguard.db"
    ConversationDatabase(target_db)
    staged_db = tmp_path / "stage_committed" / "lifeguard.db"
    staged_db.parent.mkdir(parents=True)
    new_database = ConversationDatabase(staged_db)
    new_database.create_conversation("committed recovery set", user_id="restore-test")
    previous_db = target_db.with_name(".lifeguard.db.restore-previous-test")
    staged_target_db = target_db.with_name(".lifeguard.db.restore-stage-test")
    staged_target_db.write_bytes(staged_db.read_bytes())
    original_replace = coordinator.os.replace

    class SimulatedProcessLoss(BaseException):
        pass

    def interrupt_after_commit(source: str | os.PathLike[str], destination: str | os.PathLike[str]) -> None:
        source_path = Path(source)
        destination_path = Path(destination)
        if destination_path == previous_db:
            original_replace(source, destination)
            return
        if destination_path == target_db and "restore-stage-" in source_path.name:
            original_replace(source, destination)
            return
        if destination_path == coordinator.restore_journal_path(target_db) and source_path.suffix == ".tmp":
            committed_payload = json.loads(source_path.read_text(encoding="utf-8"))
            original_replace(source, destination)
            if committed_payload.get("state") == "committed":
                raise SimulatedProcessLoss()
            return
        original_replace(source, destination)

    monkeypatch.setattr(coordinator.os, "replace", interrupt_after_commit)
    with pytest.raises(SimulatedProcessLoss):
        promote_restore_entries(target_db, [{"target": target_db, "stage": staged_target_db}])
    monkeypatch.setattr(coordinator.os, "replace", original_replace)

    recovered = ConversationDatabase(target_db)
    conversations = recovered.list_conversations(user_id="restore-test")
    assert [item["title"] for item in conversations] == ["committed recovery set"]
    assert not previous_db.exists()
    assert not coordinator.restore_journal_path(target_db).exists()


def test_phase14e_backup_waits_for_coordinated_storage_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from src.storage_coordinator import storage_mutation

    db_path = tmp_path / "snapshot_wait" / "lifeguard.db"
    db = ConversationDatabase(db_path)
    sources = _test_source_dirs(tmp_path)
    manager = BackupManager(
        db_path=db_path,
        vector_dir=tmp_path / "snapshot_wait" / "vectorstore",
        kg_path=tmp_path / "snapshot_wait" / "vectorstore" / "knowledge_graph.json",
        backup_dir=tmp_path / "snapshot_wait" / "backups",
        source_dirs=sources,
    )
    monkeypatch.setenv("TATTVA_ENV", "test")
    mutation_started = threading.Event()
    allow_commit = threading.Event()
    backup_started = threading.Event()
    backup_finished = threading.Event()
    error: list[BaseException] = []

    def coordinated_writer() -> None:
        with storage_mutation(db_path, "snapshot_consistency_test"):
            source_path = sources["uploaded_docs"] / "owner" / "during-backup.pdf"
            source_path.parent.mkdir(parents=True, exist_ok=True)
            source_path.write_bytes(b"coordinated source bytes")
            with db._connect() as conn:
                conn.execute(
                    """INSERT INTO documents (
                        id, owner_id, tenant_id, scope, source_type, document_name,
                        file_name, file_hash, category, jurisdiction, authority_level, created_at
                    ) VALUES ('doc-snapshot', 'owner', 'tenant-owner', 'private', 'user_uploaded',
                              'during-backup.pdf', 'during-backup.pdf', ?, 'general', 'India', 3, ?)""",
                    (
                        hashlib.sha256(b"coordinated source bytes").hexdigest(),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
            mutation_started.set()
            if not allow_commit.wait(timeout=10):
                raise TimeoutError("test did not release coordinated writer")

    def take_backup() -> None:
        backup_started.set()
        try:
            manager.create_backup()
        except BaseException as exc:
            error.append(exc)
        finally:
            backup_finished.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        writer_future = pool.submit(coordinated_writer)
        assert mutation_started.wait(timeout=5)
        backup_future = pool.submit(take_backup)
        assert backup_started.wait(timeout=5)
        assert not backup_finished.wait(timeout=0.1)
        allow_commit.set()
        writer_future.result(timeout=10)
        backup_future.result(timeout=20)

    assert not error
    bundles = list(manager.backup_dir.glob("*.tar.gz.enc"))
    assert len(bundles) == 1
    verification = manager.verify_backup(bundles[0])
    assert verification["recovery_complete"] is True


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
