"""
Encrypted Online Backup & Restore Manager for TATTVA (Phase 14).

Uses SQLite's online `sqlite3.Connection.backup()` API to capture a consistent
database snapshot alongside FAISS/NumPy vector store and Knowledge Graph state,
packs into a compressed archive, encrypts with AES-256-GCM (never storing the
key alongside the backup), and verifies SHA-256 integrity before restore.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.connectors.crypto import CryptoConfigError


def _derive_backup_key(override_key: str | None = None) -> bytes:
    raw = override_key if override_key is not None else (
        os.getenv("TATTVA_BACKUP_KEY") or os.getenv("TATTVA_SECRET_KEY")
    )
    env_mode = (os.getenv("TATTVA_ENV") or "").strip().lower()
    if not raw:
        if env_mode in ("development", "test"):
            raw = "tattva-dev-backup-key-change-me"
        else:
            raise CryptoConfigError(
                "Missing backup encryption key: configure TATTVA_BACKUP_KEY or TATTVA_SECRET_KEY."
            )
    if len(raw) < 12:
        raise CryptoConfigError("Backup encryption key must be at least 12 characters.")
    return hashlib.sha256(f"tattva:backup:gcm:v1:{raw}".encode("utf-8")).digest()


class BackupError(RuntimeError):
    """Raised on backup creation, verification, or restore failure."""


class BackupManager:
    """Creates, verifies, prunes, and restores encrypted TATTVA state backups."""

    def __init__(
        self,
        db_path: Path,
        vector_dir: Path,
        kg_path: Path,
        backup_dir: Path,
    ) -> None:
        self.db_path = Path(db_path)
        self.vector_dir = Path(vector_dir)
        self.kg_path = Path(kg_path)
        self.backup_dir = Path(backup_dir)

    def create_backup(
        self,
        keep_last: int = 7,
        override_key: str | None = None,
    ) -> dict[str, Any]:
        if not self.db_path.exists():
            raise BackupError(f"Source database does not exist: {self.db_path}")

        self.backup_dir.mkdir(parents=True, exist_ok=True)
        key = _derive_backup_key(override_key)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        bundle_name = f"tattva_backup_{ts}.tar.gz.enc"
        out_path = self.backup_dir / bundle_name
        meta_path = self.backup_dir / f"tattva_backup_{ts}.manifest.json"

        with tempfile.TemporaryDirectory() as tmp_str:
            stage = Path(tmp_str)
            staged_db = stage / "lifeguard.db"

            # SQLite online backup API (safe with WAL mode active)
            src_conn = sqlite3.connect(str(self.db_path), timeout=5.0)
            dst_conn = sqlite3.connect(str(staged_db))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()

            staged_vec = stage / "vectorstore"
            staged_vec.mkdir(parents=True, exist_ok=True)
            if self.vector_dir.exists():
                for item in self.vector_dir.iterdir():
                    if item.is_file():
                        shutil.copy2(item, staged_vec / item.name)

            if self.kg_path.exists() and self.kg_path.is_file():
                shutil.copy2(self.kg_path, stage / "knowledge_graph.json")

            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
                for path in sorted(stage.rglob("*")):
                    if path.is_file():
                        tf.add(path, arcname=str(path.relative_to(stage)).replace("\\", "/"))
            plaintext_archive = tar_buf.getvalue()

        salt = os.urandom(16)
        nonce = os.urandom(12)
        enc_key = hashlib.pbkdf2_hmac("sha256", key, salt, 100_000, dklen=32)
        aad = f"tattva-backup-v1|{bundle_name}".encode("utf-8")
        ciphertext = AESGCM(enc_key).encrypt(nonce, plaintext_archive, aad)
        encrypted_blob = salt + nonce + ciphertext
        out_path.write_bytes(encrypted_blob)

        digest = hashlib.sha256(encrypted_blob).hexdigest()
        manifest = {
            "version": 1,
            "bundle_name": bundle_name,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sha256_ciphertext": digest,
            "sha256_archive": hashlib.sha256(plaintext_archive).hexdigest(),
            "size_bytes": len(encrypted_blob),
        }
        meta_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        self._prune_retention(keep_last=keep_last)
        return {"backup_path": str(out_path), "manifest_path": str(meta_path), "manifest": manifest}

    def _prune_retention(self, keep_last: int) -> None:
        if keep_last < 1:
            return
        bundles = sorted(self.backup_dir.glob("tattva_backup_*.tar.gz.enc"))
        for old_bundle in bundles[:-keep_last]:
            stem = old_bundle.name.removesuffix(".tar.gz.enc")
            old_bundle.unlink(missing_ok=True)
            (self.backup_dir / f"{stem}.manifest.json").unlink(missing_ok=True)

    def verify_backup(
        self,
        backup_path: Path,
        override_key: str | None = None,
    ) -> dict[str, Any]:
        bpath = Path(backup_path)
        if not bpath.exists():
            raise BackupError(f"Backup file not found: {bpath}")
        stem = bpath.name.removesuffix(".tar.gz.enc")
        mpath = bpath.parent / f"{stem}.manifest.json"
        if not mpath.exists():
            raise BackupError(f"Backup manifest missing: {mpath}")

        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        blob = bpath.read_bytes()
        if hashlib.sha256(blob).hexdigest() != manifest.get("sha256_ciphertext"):
            raise BackupError("Backup ciphertext SHA-256 checksum mismatch.")
        if len(blob) < 44:
            raise BackupError("Corrupted encrypted backup payload.")

        key = _derive_backup_key(override_key)
        salt, nonce, ct = blob[:16], blob[16:28], blob[28:]
        enc_key = hashlib.pbkdf2_hmac("sha256", key, salt, 100_000, dklen=32)
        aad = f"tattva-backup-v1|{bpath.name}".encode("utf-8")
        try:
            archive_bytes = AESGCM(enc_key).decrypt(nonce, ct, aad)
        except InvalidTag as exc:
            raise BackupError("Backup authentication tag verification failed.") from exc

        if hashlib.sha256(archive_bytes).hexdigest() != manifest.get("sha256_archive"):
            raise BackupError("Decrypted archive SHA-256 checksum mismatch.")

        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
            names = tf.getnames()
            if "lifeguard.db" not in names:
                raise BackupError("Backup archive is missing lifeguard.db.")
        return {"verified": True, "files": names, "manifest": manifest}

    def restore_backup(
        self,
        backup_path: Path,
        target_db_path: Path | None = None,
        target_vector_dir: Path | None = None,
        target_kg_path: Path | None = None,
        confirm_overwrite: bool = False,
        override_key: str | None = None,
    ) -> dict[str, Any]:
        dst_db = Path(target_db_path or self.db_path)
        dst_vec = Path(target_vector_dir or self.vector_dir)
        dst_kg = Path(target_kg_path or self.kg_path)

        if dst_db.exists() and not confirm_overwrite:
            raise BackupError(
                "Target database already exists; pass confirm_overwrite=True to explicitly authorize overwrite."
            )

        self.verify_backup(backup_path=backup_path, override_key=override_key)
        bpath = Path(backup_path)
        blob = bpath.read_bytes()
        key = _derive_backup_key(override_key)
        salt, nonce, ct = blob[:16], blob[16:28], blob[28:]
        enc_key = hashlib.pbkdf2_hmac("sha256", key, salt, 100_000, dklen=32)
        aad = f"tattva-backup-v1|{bpath.name}".encode("utf-8")
        archive_bytes = AESGCM(enc_key).decrypt(nonce, ct, aad)

        with tempfile.TemporaryDirectory() as tmp_str:
            extract_dir = Path(tmp_str)
            with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
                for member in tf.getmembers():
                    if member.name.startswith("/") or ".." in Path(member.name).parts:
                        raise BackupError(f"Unsafe archive entry rejected: {member.name}")
                tf.extractall(extract_dir)

            dst_db.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(extract_dir / "lifeguard.db", dst_db)

            dst_vec.mkdir(parents=True, exist_ok=True)
            src_vec = extract_dir / "vectorstore"
            if src_vec.exists():
                for item in src_vec.iterdir():
                    if item.is_file():
                        shutil.copy2(item, dst_vec / item.name)

            src_kg = extract_dir / "knowledge_graph.json"
            if src_kg.exists():
                dst_kg.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_kg, dst_kg)

        # Run SQLite integrity check on restored database
        conn = sqlite3.connect(str(dst_db))
        try:
            chk = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        finally:
            conn.close()
        if str(chk).lower() != "ok":
            raise BackupError(f"Restored database failed integrity_check: {chk}")

        return {"restored": True, "target_db_path": str(dst_db), "integrity_check": chk}
