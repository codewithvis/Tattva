"""
Encrypted Online Backup & Restore Manager for TATTVA (Phase 14).

Uses SQLite's online `sqlite3.Connection.backup()` API to capture a consistent
database snapshot alongside FAISS/NumPy vector store and Knowledge Graph state,
packs into a compressed archive, encrypts with AES-256-GCM (never storing the
key alongside the backup), and verifies SHA-256 integrity before restore.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any, Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from config import Config
from src.connectors.crypto import CryptoConfigError
from src.knowledge_graph import KnowledgeGraphStore
from src.storage_coordinator import (
    StorageRecoveryError,
    ensure_storage_ready,
    promote_restore_entries,
    recover_interrupted_restore,
    restore_journal_path,
    storage_mutation,
    storage_snapshot_lock,
)
from src.utils import interprocess_lock
from src.vector_store import FAISSVectorStore, VectorStoreError

class BackupError(RuntimeError):
    """Raised on backup creation, verification, or restore failure."""


_BACKUP_FORMAT_VERSION = 2
_BACKUP_ALGORITHM = "AES-256-GCM"
_BACKUP_MAGIC = b"TATTVA-BACKUP\x02"
_MIN_BACKUP_KEY_LENGTH = 32
_DEV_BACKUP_KEY_V2 = "tattva-dev-backup-key-change-me-v2"
_DEV_BACKUP_KEY_LEGACY = "tattva-dev-backup-key-change-me"
_BACKUP_KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_INVENTORY_VERSION = 1
_MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
_MAX_ARCHIVE_ENTRY_BYTES = 1024 * 1024 * 1024
_MAX_ARCHIVE_EXPANDED_BYTES = 8 * 1024 * 1024 * 1024
_MAX_ARCHIVE_ENTRIES = 100_000
_VECTORSTORE_FILES = {
    "index.faiss",
    "vectors.npy",
    "metadata.json",
    "index_info.json",
    "knowledge_graph.json",
}
_SOURCE_ROOTS = {"uploaded_docs", "government_docs", "processed"}


def _safe_archive_path(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise BackupError("Backup archive contains an invalid path.")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise BackupError("Backup archive contains an unsafe path.")
    return path


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as file_obj:
        while chunk := file_obj.read(1024 * 1024):
            size += len(chunk)
            if size > _MAX_ARCHIVE_ENTRY_BYTES:
                raise BackupError("A backup input file exceeds the configured size limit.")
            digest.update(chunk)
    return size, digest.hexdigest()


def _file_inventory_entry(path: Path, archive_name: str, role: str) -> dict[str, Any]:
    size, digest = _hash_file(path)
    return {"path": archive_name, "role": role, "size_bytes": size, "sha256": digest}


def _copy_stable_file(source: Path, destination: Path, archive_name: str, role: str) -> dict[str, Any]:
    before = source.stat(follow_symlinks=False)
    if not source.is_file() or source.is_symlink():
        raise BackupError("Backup input contains a symlink or non-regular file.")
    if before.st_size > _MAX_ARCHIVE_ENTRY_BYTES:
        raise BackupError("A backup input file exceeds the configured size limit.")
    before_hash_size, before_hash = _hash_file(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination, follow_symlinks=False)
    after = source.stat(follow_symlinks=False)
    copied_size, copied_hash = _hash_file(destination)
    after_hash_size, after_hash = _hash_file(source)
    if (
        before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or before_hash_size != copied_size
        or before_hash != copied_hash
        or after_hash_size != copied_size
        or after_hash != copied_hash
    ):
        raise BackupError("A persisted file changed during the backup snapshot; retry the backup.")
    return {"path": archive_name, "role": role, "size_bytes": copied_size, "sha256": copied_hash}


def _copy_source_tree(source_root: Path, destination_root: Path, archive_root: str, role: str) -> list[dict[str, Any]]:
    source_root = Path(source_root)
    destination_root.mkdir(parents=True, exist_ok=True)
    if source_root.is_symlink():
        raise BackupError("Configured backup source root may not be a symlink.")
    source_root.mkdir(parents=True, exist_ok=True)
    inventory: list[dict[str, Any]] = []

    def visit(current: Path) -> None:
        for child in sorted(current.iterdir(), key=lambda item: item.name.casefold()):
            if child.is_symlink():
                raise BackupError("Backup source tree contains a symlink.")
            relative = child.relative_to(source_root)
            archive_name = str(PurePosixPath(archive_root, *relative.parts))
            _safe_archive_path(archive_name)
            if child.is_dir():
                visit(child)
            elif child.is_file():
                inventory.append(
                    _copy_stable_file(
                        child,
                        destination_root / relative,
                        archive_name,
                        role,
                    )
                )
            else:
                raise BackupError("Backup source tree contains an unsupported file type.")

    visit(source_root)
    return inventory


def _copy_vector_store(source_root: Path, destination_root: Path) -> list[dict[str, Any]]:
    destination_root.mkdir(parents=True, exist_ok=True)
    if not source_root.exists():
        return []
    if source_root.is_symlink() or not source_root.is_dir():
        raise BackupError("Vector-store root is not a regular directory.")

    inventory: list[dict[str, Any]] = []
    for child in sorted(source_root.iterdir(), key=lambda item: item.name.casefold()):
        if child.name in {".vectorstore.lock", ".knowledge_graph.lock"}:
            continue
        if child.name.startswith(".") and ".tmp." in child.name:
            raise BackupError("Vector store contains an interrupted temporary write; repair it before backup.")
        if child.name not in _VECTORSTORE_FILES:
            raise BackupError(f"Unexpected persisted vector-store entry: {child.name}")
        inventory.append(
            _copy_stable_file(child, destination_root / child.name, f"vectorstore/{child.name}", "vectorstore")
        )
    return inventory


def _validate_database_file(db_path: Path) -> None:
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
            if str(integrity).lower() != "ok":
                raise BackupError("Snapshot SQLite database failed integrity_check.")
            conn.execute("SELECT 1 FROM documents LIMIT 1;").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        raise BackupError("Snapshot SQLite database is invalid or lacks the TATTVA schema.") from None


def _load_and_validate_vector_store(vector_dir: Path) -> FAISSVectorStore | None:
    metadata_path = vector_dir / "metadata.json"
    info_path = vector_dir / "index_info.json"
    index_path = vector_dir / "index.faiss"
    numpy_path = vector_dir / "vectors.npy"
    if not any(path.exists() for path in (metadata_path, info_path, index_path, numpy_path)):
        return None
    if not metadata_path.is_file() or not info_path.is_file():
        raise BackupError("Vector store is incomplete: metadata.json and index_info.json are required.")
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
        if not isinstance(info, dict) or not isinstance(info.get("embedding_model"), str):
            raise ValueError("missing embedding model")
        backend = info.get("vector_backend")
        if backend not in ("faiss", "numpy"):
            raise ValueError("unsupported vector backend")
        store = FAISSVectorStore(
            store_dir=vector_dir,
            embedding_model=info["embedding_model"],
            backend=backend,
        )
        store.load()
        if backend == "faiss":
            if not index_path.is_file() or numpy_path.exists() or store.index is None:
                raise ValueError("FAISS index files do not match index metadata")
            row_count = int(store.index.ntotal)
        else:
            if not numpy_path.is_file() or index_path.exists() or store.vectors is None:
                raise ValueError("NumPy index files do not match index metadata")
            row_count = int(store.vectors.shape[0])
        if row_count != len(store.metadata):
            raise ValueError("vector count does not match metadata count")
        return store
    except (OSError, ValueError, json.JSONDecodeError, VectorStoreError):
        raise BackupError("Vector store failed validation using the application loader.") from None


def _load_and_validate_graph(vector_dir: Path) -> KnowledgeGraphStore | None:
    graph_path = vector_dir / KnowledgeGraphStore.GRAPH_FILENAME
    if not graph_path.exists():
        return None
    try:
        graph = KnowledgeGraphStore(store_dir=vector_dir)
        if not graph.load():
            raise ValueError("graph loader did not load the graph")
        return graph
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        raise BackupError("Knowledge Graph failed validation using the application loader.") from None


def _validate_recovery_snapshot(root: Path, inventory_entries: list[dict[str, Any]]) -> None:
    root = Path(root)
    inventory = {entry["path"]: entry for entry in inventory_entries}
    if len(inventory) != len(inventory_entries):
        raise BackupError("Recovery inventory contains duplicate paths.")

    _validate_recovery_paths(
        root / "lifeguard.db",
        root / "vectorstore",
        {name: root / "sources" / name for name in _SOURCE_ROOTS},
        inventory,
    )


def _enforce_inventory_limits(entries: list[dict[str, Any]]) -> None:
    if len(entries) > _MAX_ARCHIVE_ENTRIES:
        raise BackupError("Backup snapshot contains too many files.")
    if sum(entry["size_bytes"] for entry in entries) > _MAX_ARCHIVE_EXPANDED_BYTES:
        raise BackupError("Backup snapshot exceeds the configured expanded-size limit.")


def _validate_recovery_paths(
    db_path: Path,
    vector_dir: Path,
    source_dirs: dict[str, Path],
    inventory: dict[str, dict[str, Any]],
) -> None:
    _validate_database_file(db_path)

    uploaded_hashes: dict[tuple[str, str], str] = {}
    official_hashes: dict[str, str] = {}
    for entry in inventory.values():
        if entry["role"] == "source:uploaded_docs":
            rel = PurePosixPath(entry["path"])
            if len(rel.parts) < 4:
                raise BackupError("Uploaded source inventory path is invalid.")
            owner_id = rel.parts[2]
            file_name = rel.parts[-1]
            uploaded_hashes[(owner_id, file_name)] = entry["sha256"]
        elif entry["role"] == "source:government_docs":
            official_hashes[entry["sha256"]] = entry["path"]

    db_conn = sqlite3.connect(str(db_path))
    db_conn.row_factory = sqlite3.Row
    try:
        document_rows = db_conn.execute(
            "SELECT id, owner_id, file_name, file_hash, source_type FROM documents;"
        ).fetchall()
    finally:
        db_conn.close()

    documents_by_id = {str(row["id"]): row for row in document_rows}
    uploaded_rows: dict[tuple[str, str], Any] = {}
    for row in document_rows:
        if row["source_type"] != "user_uploaded":
            continue
        owner_id = str(row["owner_id"] or "")
        file_name = str(row["file_name"] or "")
        if not owner_id or Path(owner_id).name != owner_id or not file_name or Path(file_name).name != file_name:
            raise BackupError("Database contains an invalid uploaded-document reference.")
        key = (owner_id, file_name)
        archived_hash = uploaded_hashes.get(key)
        if archived_hash is None or archived_hash != row["file_hash"]:
            raise BackupError("A database-referenced uploaded PDF is missing or has a mismatched hash.")
        source_file = source_dirs["uploaded_docs"] / owner_id / file_name
        try:
            source_size, source_hash = _hash_file(source_file)
        except OSError:
            raise BackupError("A database-referenced uploaded PDF is missing from the recovery set.") from None
        if source_hash != row["file_hash"] or source_size != inventory[
            f"sources/uploaded_docs/{owner_id}/{file_name}"
        ]["size_bytes"]:
            raise BackupError("A database-referenced uploaded PDF does not match its recovery inventory.")
        uploaded_rows[key] = row

    vector_store = _load_and_validate_vector_store(vector_dir)
    graph = _load_and_validate_graph(vector_dir)
    vector_doc_ids: set[str] = set()
    if vector_store is not None:
        for item in vector_store.metadata:
            file_hash = str(item.get("file_hash") or "")
            source_type = str(item.get("source_type") or "")
            doc_id = str(item.get("doc_id") or "")
            if doc_id:
                vector_doc_ids.add(doc_id)
            if source_type == "official":
                if file_hash not in official_hashes:
                    raise BackupError("An official vector source is missing or has a mismatched PDF hash.")
            elif source_type == "user_uploaded":
                owner_id = str(item.get("owner_id") or "")
                matching_document = next(
                    (
                        row
                        for row in uploaded_rows.values()
                        if row["file_hash"] == file_hash
                        and (not owner_id or str(row["owner_id"]) == owner_id)
                        and (not doc_id or str(row["id"]) == doc_id)
                    ),
                    None,
                )
                if matching_document is None:
                    raise BackupError("An uploaded vector chunk has no matching database/source document.")
            else:
                raise BackupError("Vector metadata contains an unsupported source type.")

    if graph is not None:
        for edge in graph.edges:
            if edge.scope == "private" and edge.doc_id:
                db_document = documents_by_id.get(edge.doc_id)
                if db_document is None and edge.doc_id not in vector_doc_ids:
                    raise BackupError("A private Knowledge Graph edge references a missing document.")
                if db_document is not None and db_document["owner_id"] != edge.owner_id:
                    raise BackupError("A private Knowledge Graph edge has inconsistent document ownership.")


def _inspect_archive(
    archive_bytes: bytes,
    manifest: dict[str, Any],
    legacy_format: bool,
) -> tuple[list[str], bool]:
    if len(archive_bytes) > _MAX_ARCHIVE_BYTES:
        raise BackupError("Backup archive exceeds the configured compressed-size limit.")
    inventory_version = manifest.get("recovery_inventory_version")
    if inventory_version not in (None, _INVENTORY_VERSION):
        raise BackupError("Unsupported recovery inventory version.")
    expects_inventory = inventory_version == _INVENTORY_VERSION
    members_by_name: dict[str, tarfile.TarInfo] = {}
    expanded_size = 0
    try:
        members: list[tarfile.TarInfo] = []
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
            for member in archive:
                members.append(member)
                if len(members) > _MAX_ARCHIVE_ENTRIES:
                    raise BackupError("Backup archive contains too many entries.")
    except BackupError:
        raise
    except (tarfile.TarError, OSError, EOFError):
        raise BackupError("Backup archive is truncated or malformed.") from None

    for member in members:
        path = _safe_archive_path(member.name)
        normalized = str(path).casefold()
        if normalized in members_by_name:
            raise BackupError("Backup archive contains duplicate or conflicting paths.")
        members_by_name[normalized] = member
        if member.isdir():
            continue
        if not member.isreg() or member.issym() or member.islnk() or member.isdev() or member.isfifo():
            raise BackupError("Backup archive contains an unsupported entry type.")
        if member.size < 0 or member.size > _MAX_ARCHIVE_ENTRY_BYTES:
            raise BackupError("Backup archive contains an oversized entry.")
        expanded_size += member.size
        if expanded_size > _MAX_ARCHIVE_EXPANDED_BYTES:
            raise BackupError("Backup archive exceeds the configured expanded-size limit.")

        parts = path.parts
        allowed = False
        if parts == ("lifeguard.db",):
            allowed = True
        elif parts == ("recovery_inventory.json",):
            allowed = True
        elif len(parts) == 2 and parts[0] == "vectorstore" and parts[1] in _VECTORSTORE_FILES | {
            ".vectorstore.lock",
            ".knowledge_graph.lock",
        }:
            allowed = True
        elif len(parts) == 2 and parts[0] == "knowledge_graph.json" and legacy_format:
            allowed = True
        elif len(parts) >= 2 and parts[0] == "sources" and parts[1] in _SOURCE_ROOTS:
            allowed = True
        if not allowed:
            raise BackupError("Backup archive contains an unexpected path or layout.")

    file_names = {
        str(_safe_archive_path(member.name))
        for member in members
        if member.isreg()
    }
    if "lifeguard.db" not in file_names:
        raise BackupError("Backup archive is missing lifeguard.db.")
    if expects_inventory and "recovery_inventory.json" not in file_names:
        raise BackupError("Backup manifest declares an inventory that the archive does not contain.")
    if not expects_inventory and "recovery_inventory.json" in file_names:
        raise BackupError("Backup archive has an unadvertised recovery inventory.")

    known_paths = set(members_by_name)
    for member_name, member in members_by_name.items():
        if not member.isreg():
            continue
        path = PurePosixPath(member_name)
        for parent in path.parents:
            parent_name = str(parent).casefold()
            parent_member = members_by_name.get(parent_name)
            if parent_member is not None and parent_member.isreg():
                raise BackupError("Backup archive contains a file/directory path conflict.")
        if member_name in known_paths and not member.isreg():
            raise BackupError("Backup archive contains duplicate or conflicting paths.")
    return sorted(file_names), expects_inventory


def _extract_validated_archive(archive_bytes: bytes, destination: Path) -> list[str]:
    destination.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
            members = archive.getmembers()
            for member in members:
                relative = _safe_archive_path(member.name)
                target = destination.joinpath(*relative.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise BackupError("Backup archive entry could not be read.")
                written = 0
                with source, open(target, "xb") as output:
                    while chunk := source.read(1024 * 1024):
                        written += len(chunk)
                        if written > member.size or written > _MAX_ARCHIVE_ENTRY_BYTES:
                            raise BackupError("Backup archive entry expanded beyond its declared size.")
                        output.write(chunk)
                if written != member.size:
                    raise BackupError("Backup archive entry is truncated.")
                extracted.append(str(relative))
    except BackupError:
        raise
    except (tarfile.TarError, OSError, EOFError):
        raise BackupError("Backup archive extraction failed validation.") from None
    return extracted


def _validate_extracted_archive(
    extract_dir: Path,
    manifest: dict[str, Any],
    archive_files: list[str],
    has_inventory: bool,
    source_dirs: dict[str, Path],
) -> tuple[bool, list[str], list[dict[str, Any]]]:
    (extract_dir / "vectorstore").mkdir(parents=True, exist_ok=True)
    inventory_path = extract_dir / "recovery_inventory.json"
    if has_inventory:
        try:
            inventory_bytes = inventory_path.read_bytes()
            inventory = json.loads(inventory_bytes)
        except (OSError, json.JSONDecodeError):
            raise BackupError("Recovery inventory is unreadable or malformed.") from None
        if hashlib.sha256(inventory_bytes).hexdigest() != manifest.get("recovery_inventory_sha256"):
            raise BackupError("Recovery inventory integrity check failed.")
        if not isinstance(inventory, dict) or inventory.get("version") != _INVENTORY_VERSION:
            raise BackupError("Unsupported recovery inventory format.")
        if set(inventory.get("roots", [])) != _SOURCE_ROOTS:
            raise BackupError("Recovery inventory does not identify all required source roots.")
        entries = inventory.get("entries")
        if not isinstance(entries, list):
            raise BackupError("Recovery inventory entries are malformed.")
        recorded: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise BackupError("Recovery inventory entry is malformed.")
            path = str(_safe_archive_path(entry.get("path")))
            if path in recorded:
                raise BackupError("Recovery inventory contains duplicate paths.")
            if not isinstance(entry.get("role"), str) or not isinstance(entry.get("sha256"), str):
                raise BackupError("Recovery inventory entry metadata is invalid.")
            if type(entry.get("size_bytes")) is not int or entry["size_bytes"] < 0:
                raise BackupError("Recovery inventory entry size is invalid.")
            recorded[path] = entry

        expected_files = set(archive_files) - {"recovery_inventory.json"}
        if set(recorded) != expected_files:
            raise BackupError("Archive file layout does not match its recovery inventory.")
        actual_inventory: list[dict[str, Any]] = []
        for rel_path, record in recorded.items():
            file_path = extract_dir.joinpath(*PurePosixPath(rel_path).parts)
            size, digest = _hash_file(file_path)
            if size != record["size_bytes"] or digest != record["sha256"]:
                raise BackupError("A recovered file does not match its inventory hash/size.")
            actual_inventory.append(record)
        for root_name in sorted(_SOURCE_ROOTS):
            (extract_dir / "sources" / root_name).mkdir(parents=True, exist_ok=True)
        _validate_recovery_snapshot(extract_dir, actual_inventory)
        return True, [], actual_inventory

    external_dependencies = [
        f"{root_name} from configured source path {source_dirs[root_name]}"
        for root_name in sorted(_SOURCE_ROOTS)
    ]
    staged_sources = extract_dir / "sources"
    legacy_inventory: list[dict[str, Any]] = []
    for root_name in sorted(_SOURCE_ROOTS):
        legacy_inventory.extend(
            _copy_source_tree(
                source_dirs[root_name],
                staged_sources / root_name,
                f"sources/{root_name}",
                f"source:{root_name}",
            )
        )

    legacy_vector_dir = extract_dir / "vectorstore"
    legacy_graph = extract_dir / "knowledge_graph.json"
    if legacy_graph.exists() and not (legacy_vector_dir / "knowledge_graph.json").exists():
        legacy_vector_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy_graph, legacy_vector_dir / "knowledge_graph.json")
    legacy_inventory = [
        _file_inventory_entry(extract_dir / "lifeguard.db", "lifeguard.db", "database"),
        *[
            _file_inventory_entry(
                extract_dir / "vectorstore" / name,
                f"vectorstore/{name}",
                "vectorstore",
            )
            for name in _VECTORSTORE_FILES
            if (extract_dir / "vectorstore" / name).is_file()
        ],
        *legacy_inventory,
    ]
    _validate_recovery_snapshot(extract_dir, legacy_inventory)
    return False, external_dependencies, legacy_inventory


def _current_key_identity() -> tuple[int, str]:
    version_value = (os.getenv("TATTVA_BACKUP_KEY_VERSION") or "1").strip()
    try:
        key_version = int(version_value)
    except ValueError as exc:
        raise CryptoConfigError("TATTVA_BACKUP_KEY_VERSION must be a positive integer.") from exc
    if key_version < 1 or key_version > 2_147_483_647:
        raise CryptoConfigError("TATTVA_BACKUP_KEY_VERSION must be a positive integer.")

    key_id = (os.getenv("TATTVA_BACKUP_KEY_ID") or f"backup-v{key_version}").strip()
    if not _BACKUP_KEY_ID_RE.fullmatch(key_id):
        raise CryptoConfigError("TATTVA_BACKUP_KEY_ID has an invalid format.")
    return key_version, key_id


def _validate_key(raw: str, *, legacy: bool = False) -> None:
    minimum = 12 if legacy else _MIN_BACKUP_KEY_LENGTH
    if len(raw) < minimum or (not legacy and len(set(raw)) < 12):
        if legacy:
            raise CryptoConfigError("Historical backup key is too short to be valid.")
        raise CryptoConfigError(
            "Backup encryption key must contain at least 32 characters with sufficient character diversity."
        )


def _ensure_independent_from_connector_keys(raw: str) -> None:
    candidate = raw.encode("utf-8")
    for name, value in os.environ.items():
        if name != "TATTVA_SECRET_KEY" and not re.fullmatch(r"TATTVA_CONNECTOR_KEY_V\d+", name):
            continue
        if value and hmac.compare_digest(candidate, value.encode("utf-8")):
            raise CryptoConfigError("Backup and connector encryption keys must be different.")


def _ensure_new_backup_key_is_not_reused(raw: str, key_version: int) -> None:
    candidate = raw.encode("utf-8")
    for name, value in os.environ.items():
        match = re.fullmatch(r"TATTVA_BACKUP_KEY_V(\d+)", name)
        if not match or int(match.group(1)) == key_version or not value:
            continue
        if hmac.compare_digest(candidate, value.encode("utf-8")):
            raise CryptoConfigError("A new backup key must differ from retained historical key versions.")


def _current_backup_key(
    override_key: str | None = None,
    *,
    require_provisioned_key: bool,
) -> tuple[str, int, str]:
    env_mode = (os.getenv("TATTVA_ENV") or "").strip().lower()
    configured_key = os.getenv("TATTVA_BACKUP_KEY") or ""
    if require_provisioned_key and env_mode == "production" and not configured_key:
        raise CryptoConfigError("Production backup creation requires TATTVA_BACKUP_KEY.")
    if require_provisioned_key and env_mode == "production" and override_key is not None:
        raise CryptoConfigError("Per-call backup key overrides are disabled for production creation.")

    key_version, key_id = _current_key_identity()
    raw = override_key if override_key is not None else configured_key
    if not raw and env_mode in ("development", "test"):
        raw = _DEV_BACKUP_KEY_V2
    if not raw:
        raise CryptoConfigError("Configure TATTVA_BACKUP_KEY before creating a backup.")

    _validate_key(raw)
    _ensure_independent_from_connector_keys(raw)
    _ensure_new_backup_key_is_not_reused(raw, key_version)
    return raw, key_version, key_id


def _backup_key_for_version(
    key_version: int,
    key_id: str,
    override_key: str | None = None,
) -> str:
    if override_key is not None:
        raw = override_key
    else:
        current_version, current_id = _current_key_identity()
        if key_version == current_version:
            raw = os.getenv("TATTVA_BACKUP_KEY") or os.getenv(
                f"TATTVA_BACKUP_KEY_V{key_version}", ""
            )
            if raw and os.getenv("TATTVA_BACKUP_KEY") and key_id != current_id:
                raise BackupError(
                    "Backup key identifier does not match the configured current key identifier."
                )
        else:
            raw = os.getenv(f"TATTVA_BACKUP_KEY_V{key_version}", "")

        env_mode = (os.getenv("TATTVA_ENV") or "").strip().lower()
        if not raw and env_mode in ("development", "test") and key_version == 1:
            raw = _DEV_BACKUP_KEY_V2
        if not raw:
            raise BackupError(
                f"Backup key version {key_version} ({key_id}) is unavailable. "
                f"Configure TATTVA_BACKUP_KEY_V{key_version} in the secret store."
            )

    _validate_key(raw)
    _ensure_independent_from_connector_keys(raw)
    return raw


def _legacy_backup_key(override_key: str | None = None) -> bytes:
    raw = override_key or os.getenv("TATTVA_LEGACY_BACKUP_KEY") or ""
    source = (os.getenv("TATTVA_LEGACY_BACKUP_KEY_SOURCE") or "").strip().lower()
    env_mode = (os.getenv("TATTVA_ENV") or "").strip().lower()

    if not raw and source == "backup":
        raw = os.getenv("TATTVA_BACKUP_KEY") or ""
    elif not raw and source == "connector":
        raw = os.getenv("TATTVA_SECRET_KEY") or ""
    elif not raw and source == "development" and env_mode in ("development", "test"):
        raw = _DEV_BACKUP_KEY_LEGACY
    elif not raw and source not in ("", "backup", "connector", "development"):
        raise BackupError("TATTVA_LEGACY_BACKUP_KEY_SOURCE is invalid.")

    if not raw:
        raise BackupError(
            "Legacy format-v1 backup detected. Configure TATTVA_LEGACY_BACKUP_KEY or "
            "explicitly select TATTVA_LEGACY_BACKUP_KEY_SOURCE after verifying its original key source."
        )
    _validate_key(raw, legacy=True)
    return hashlib.sha256(f"tattva:backup:gcm:v1:{raw}".encode("utf-8")).digest()


def _derive_v2_key(raw: str, salt: bytes, key_version: int, key_id: str) -> bytes:
    master = hashlib.sha256(
        f"tattva:backup:gcm:v2:{key_version}:{key_id}:{raw}".encode("utf-8")
    ).digest()
    return hashlib.pbkdf2_hmac("sha256", master, salt, 100_000, dklen=32)


def _build_v2_aad(bundle_name: str, key_id: str, key_version: int, created_at: str) -> bytes:
    return (
        f"tattva-backup-v2|{_BACKUP_FORMAT_VERSION}|{bundle_name}|{key_id}|"
        f"{key_version}|{_BACKUP_ALGORITHM}|{created_at}"
    ).encode("utf-8")


def _remove_restore_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


class BackupManager:
    """Creates, verifies, prunes, and restores encrypted TATTVA state backups."""

    def __init__(
        self,
        db_path: Path,
        vector_dir: Path,
        kg_path: Path,
        backup_dir: Path,
        source_dirs: dict[str, Path] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.vector_dir = Path(vector_dir)
        self.kg_path = Path(kg_path)
        self.backup_dir = Path(backup_dir)
        self.source_dirs = {
            "uploaded_docs": Path(Config.UPLOADED_DOCS_DIR),
            "government_docs": Path(Config.GOVERNMENT_DOCS_DIR),
            "processed": Path(Config.PROCESSED_DATA_DIR),
        } if source_dirs is None else {key: Path(value) for key, value in source_dirs.items()}
        if set(self.source_dirs) != _SOURCE_ROOTS:
            raise ValueError("source_dirs must define uploaded_docs, government_docs, and processed roots.")

    def create_backup(
        self,
        keep_last: int = 7,
        override_key: str | None = None,
    ) -> dict[str, Any]:
        with storage_snapshot_lock(self.db_path):
            ensure_storage_ready(self.db_path)
            return self._create_backup_locked(keep_last=keep_last, override_key=override_key)

    def _create_backup_locked(
        self,
        keep_last: int,
        override_key: str | None,
    ) -> dict[str, Any]:
        if not self.db_path.exists():
            raise BackupError(f"Source database does not exist: {self.db_path}")

        raw_key, key_version, key_id = _current_backup_key(
            override_key,
            require_provisioned_key=True,
        )
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        created_at = datetime.now(timezone.utc).isoformat()
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        bundle_name = f"tattva_backup_{ts}_{uuid.uuid4().hex[:8]}.tar.gz.enc"
        out_path = self.backup_dir / bundle_name
        meta_path = self.backup_dir / f"{Path(bundle_name).name.removesuffix('.tar.gz.enc')}.manifest.json"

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
            inventory_entries: list[dict[str, Any]] = [
                _file_inventory_entry(staged_db, "lifeguard.db", "database")
            ]

            with interprocess_lock(self.vector_dir / ".vectorstore.lock"):
                with interprocess_lock(self.vector_dir / ".knowledge_graph.lock"):
                    inventory_entries.extend(_copy_vector_store(self.vector_dir, staged_vec))
                    expected_graph = (self.vector_dir / KnowledgeGraphStore.GRAPH_FILENAME).resolve(strict=False)
                    configured_graph = self.kg_path.resolve(strict=False)
                    if configured_graph != expected_graph and self.kg_path.exists():
                        if (staged_vec / KnowledgeGraphStore.GRAPH_FILENAME).exists():
                            raise BackupError("Configured graph paths conflict; refusing an ambiguous snapshot.")
                        inventory_entries.append(
                            _copy_stable_file(
                                self.kg_path,
                                staged_vec / KnowledgeGraphStore.GRAPH_FILENAME,
                                f"vectorstore/{KnowledgeGraphStore.GRAPH_FILENAME}",
                                "vectorstore",
                            )
                        )

            staged_sources = stage / "sources"
            for root_name in sorted(self.source_dirs):
                inventory_entries.extend(
                    _copy_source_tree(
                        self.source_dirs[root_name],
                        staged_sources / root_name,
                        f"sources/{root_name}",
                        f"source:{root_name}",
                    )
                )

            _validate_recovery_snapshot(stage, inventory_entries)
            _enforce_inventory_limits(inventory_entries)
            inventory = {
                "version": _INVENTORY_VERSION,
                "roots": sorted(self.source_dirs),
                "entries": sorted(inventory_entries, key=lambda item: item["path"]),
            }
            inventory_bytes = json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode("utf-8")
            (stage / "recovery_inventory.json").write_bytes(inventory_bytes)

            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
                for path in sorted(stage.rglob("*")):
                    if path.is_file() and path.name not in {
                        ".vectorstore.lock",
                        ".knowledge_graph.lock",
                    }:
                        tf.add(path, arcname=str(path.relative_to(stage)).replace("\\", "/"))
            plaintext_archive = tar_buf.getvalue()

        if len(plaintext_archive) > _MAX_ARCHIVE_BYTES:
            raise BackupError("Expanded backup archive exceeds the configured size limit.")

        salt = os.urandom(16)
        nonce = os.urandom(12)
        enc_key = _derive_v2_key(raw_key, salt, key_version, key_id)
        aad = _build_v2_aad(bundle_name, key_id, key_version, created_at)
        try:
            ciphertext = AESGCM(enc_key).encrypt(nonce, plaintext_archive, aad)
        except Exception as exc:
            raise BackupError("Backup encryption failed; no backup artifacts were published.") from None
        encrypted_blob = _BACKUP_MAGIC + salt + nonce + ciphertext

        digest = hashlib.sha256(encrypted_blob).hexdigest()
        manifest = {
            "version": _BACKUP_FORMAT_VERSION,
            "format_version": _BACKUP_FORMAT_VERSION,
            "encryption_algorithm": _BACKUP_ALGORITHM,
            "key_id": key_id,
            "key_version": key_version,
            "bundle_name": bundle_name,
            "created_at": created_at,
            "sha256_ciphertext": digest,
            "sha256_archive": hashlib.sha256(plaintext_archive).hexdigest(),
            "size_bytes": len(encrypted_blob),
            "recovery_inventory_version": _INVENTORY_VERSION,
            "recovery_inventory_sha256": hashlib.sha256(inventory_bytes).hexdigest(),
        }

        if out_path.exists() or meta_path.exists():
            raise BackupError("Backup artifact name collision; retry backup creation.")
        staged_bundle = self.backup_dir / f".{bundle_name}.{uuid.uuid4().hex}.tmp"
        staged_manifest = self.backup_dir / f".{meta_path.name}.{uuid.uuid4().hex}.tmp"
        published_bundle = False
        try:
            with open(staged_bundle, "xb") as bundle_file:
                bundle_file.write(encrypted_blob)
                bundle_file.flush()
                os.fsync(bundle_file.fileno())
            with open(staged_manifest, "xb") as manifest_file:
                manifest_file.write(json.dumps(manifest, indent=2).encode("utf-8"))
                manifest_file.flush()
                os.fsync(manifest_file.fileno())
            os.replace(staged_bundle, out_path)
            published_bundle = True
            os.replace(staged_manifest, meta_path)
        except Exception:
            staged_bundle.unlink(missing_ok=True)
            staged_manifest.unlink(missing_ok=True)
            if published_bundle:
                out_path.unlink(missing_ok=True)
            raise BackupError("Unable to publish encrypted backup artifacts.") from None

        self._prune_retention(keep_last=keep_last)
        return {"backup_path": str(out_path), "manifest_path": str(meta_path), "manifest": manifest}

    def _prune_retention(self, keep_last: int) -> None:
        if keep_last < 1:
            return
        verified: list[tuple[datetime, Path, Path]] = []
        for bundle in self.backup_dir.glob("tattva_backup_*.tar.gz.enc"):
            stem = bundle.name.removesuffix(".tar.gz.enc")
            manifest_path = self.backup_dir / f"{stem}.manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest, archive_bytes, names, _legacy, has_inventory = self._decode_backup(bundle)
                if not has_inventory:
                    continue
                with tempfile.TemporaryDirectory(prefix="tattva-retention-verify-") as tmp_dir:
                    extracted = Path(tmp_dir)
                    _extract_validated_archive(archive_bytes, extracted)
                    complete, dependencies, _entries = _validate_extracted_archive(
                        extracted,
                        manifest,
                        names,
                        has_inventory,
                        self.source_dirs,
                    )
                if not complete or dependencies:
                    continue
                created_at = datetime.fromisoformat(manifest["created_at"])
                verified.append((created_at, bundle, manifest_path))
            except (BackupError, KeyError, TypeError, ValueError, OSError):
                # Unknown, incomplete, or unavailable-key artifacts are retained, never pruned.
                continue

        verified.sort(key=lambda item: (item[0], item[1].name))
        for _created_at, old_bundle, manifest_path in verified[:-keep_last]:
            try:
                manifest_path.unlink(missing_ok=True)
                old_bundle.unlink(missing_ok=True)
            except OSError:
                # An interrupted prune can leave an orphan artifact, but cannot remove a newer valid set.
                continue

    def _decode_backup(
        self,
        backup_path: Path,
        override_key: str | None = None,
    ) -> tuple[dict[str, Any], bytes, list[str], bool, bool]:
        bpath = Path(backup_path)
        if not bpath.exists():
            raise BackupError(f"Backup file not found: {bpath}")
        stem = bpath.name.removesuffix(".tar.gz.enc")
        mpath = bpath.parent / f"{stem}.manifest.json"
        if not mpath.exists():
            raise BackupError(f"Backup manifest missing: {mpath}")

        try:
            manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise BackupError("Backup manifest is unreadable or invalid.") from None
        if not isinstance(manifest, dict) or manifest.get("bundle_name") != bpath.name:
            raise BackupError("Backup manifest does not match the selected backup file.")

        format_version = manifest.get("format_version")
        if format_version is None:
            if manifest.get("version") != 1 or any(
                field in manifest for field in ("encryption_algorithm", "key_id", "key_version")
            ):
                raise BackupError("Unsupported or ambiguous legacy backup format.")
            legacy_format = True
        elif type(format_version) is int and format_version == _BACKUP_FORMAT_VERSION:
            if manifest.get("version") != _BACKUP_FORMAT_VERSION:
                raise BackupError("Backup manifest version fields do not agree.")
            if manifest.get("encryption_algorithm") != _BACKUP_ALGORITHM:
                raise BackupError("Unsupported backup encryption algorithm.")
            legacy_format = False
        else:
            raise BackupError("Unsupported backup format version.")

        try:
            if bpath.stat().st_size > _MAX_ARCHIVE_BYTES:
                raise BackupError("Encrypted backup exceeds the configured size limit.")
            blob = bpath.read_bytes()
        except BackupError:
            raise
        except OSError:
            raise BackupError("Backup file could not be read.") from None
        if manifest.get("size_bytes") != len(blob):
            raise BackupError("Backup size does not match its integrity manifest.")
        expected_ciphertext_hash = manifest.get("sha256_ciphertext")
        if not isinstance(expected_ciphertext_hash, str) or hashlib.sha256(blob).hexdigest() != expected_ciphertext_hash:
            raise BackupError("Backup ciphertext SHA-256 checksum mismatch.")

        if legacy_format:
            if len(blob) < 44:
                raise BackupError("Corrupted legacy backup payload.")
            master_key = _legacy_backup_key(override_key)
            salt, nonce, ciphertext = blob[:16], blob[16:28], blob[28:]
            enc_key = hashlib.pbkdf2_hmac("sha256", master_key, salt, 100_000, dklen=32)
            aad = f"tattva-backup-v1|{bpath.name}".encode("utf-8")
        else:
            key_id = manifest.get("key_id")
            key_version = manifest.get("key_version")
            created_at = manifest.get("created_at")
            if not isinstance(key_id, str) or not _BACKUP_KEY_ID_RE.fullmatch(key_id):
                raise BackupError("Backup key identifier is missing or invalid.")
            if type(key_version) is not int or key_version < 1 or key_version > 2_147_483_647:
                raise BackupError("Backup key version is missing or invalid.")
            if not isinstance(created_at, str) or not created_at:
                raise BackupError("Backup creation timestamp is missing or invalid.")
            if not blob.startswith(_BACKUP_MAGIC):
                raise BackupError("Backup envelope does not match its declared format.")
            header_end = len(_BACKUP_MAGIC)
            if len(blob) < header_end + 44:
                raise BackupError("Corrupted encrypted backup payload.")
            raw_key = _backup_key_for_version(key_version, key_id, override_key)
            salt_start = header_end
            nonce_start = salt_start + 16
            ciphertext_start = nonce_start + 12
            salt = blob[salt_start:nonce_start]
            nonce = blob[nonce_start:ciphertext_start]
            ciphertext = blob[ciphertext_start:]
            enc_key = _derive_v2_key(raw_key, salt, key_version, key_id)
            aad = _build_v2_aad(bpath.name, key_id, key_version, created_at)

        try:
            archive_bytes = AESGCM(enc_key).decrypt(nonce, ciphertext, aad)
        except InvalidTag:
            message = (
                "Legacy backup authentication failed; verify the explicitly selected historical key."
                if legacy_format
                else "Backup authentication failed; verify the configured backup key."
            )
            raise BackupError(message) from None

        if hashlib.sha256(archive_bytes).hexdigest() != manifest.get("sha256_archive"):
            raise BackupError("Decrypted archive SHA-256 checksum mismatch.")

        names, has_inventory = _inspect_archive(archive_bytes, manifest, legacy_format)
        return manifest, archive_bytes, names, legacy_format, has_inventory

    def _verify_backup_locked(
        self,
        backup_path: Path,
        override_key: str | None = None,
    ) -> dict[str, Any]:
        manifest, archive_bytes, names, legacy_format, has_inventory = self._decode_backup(
            backup_path,
            override_key,
        )
        with tempfile.TemporaryDirectory(prefix="tattva-verify-") as tmp_dir:
            extract_dir = Path(tmp_dir)
            _extract_validated_archive(archive_bytes, extract_dir)
            complete, dependencies, _inventory_entries = _validate_extracted_archive(
                extract_dir,
                manifest,
                names,
                has_inventory,
                self.source_dirs,
            )
        return {
            "verified": True,
            "files": names,
            "manifest": manifest,
            "legacy_format": legacy_format,
            "recovery_complete": complete,
            "external_dependencies": dependencies,
        }

    def verify_backup(
        self,
        backup_path: Path,
        override_key: str | None = None,
    ) -> dict[str, Any]:
        with storage_snapshot_lock(self.db_path):
            ensure_storage_ready(self.db_path)
            return self._verify_backup_locked(backup_path, override_key)

    @staticmethod
    def _stage_and_promote_targets(
        db_path: Path,
        targets: list[tuple[Path, Path]],
        validate_staged: Callable[[dict[str, Path]], None] | None = None,
    ) -> None:
        token = uuid.uuid4().hex
        journal_entries: list[dict[str, str]] = []
        staged_paths: list[Path] = []
        staged_by_target: dict[str, Path] = {}
        try:
            for source_path, target_path in targets:
                target_path = Path(target_path)
                source_path = Path(source_path)
                target_path.parent.mkdir(parents=True, exist_ok=True)
                stage_path = target_path.with_name(
                    f".{target_path.name}.restore-stage-{token}"
                )
                if source_path.is_dir():
                    shutil.copytree(
                        source_path,
                        stage_path,
                        symlinks=False,
                        ignore=shutil.ignore_patterns(".vectorstore.lock", ".knowledge_graph.lock"),
                    )
                elif source_path.is_file():
                    shutil.copy2(source_path, stage_path)
                else:
                    raise BackupError("A staged recovery target is missing or has an invalid type.")
                staged_paths.append(stage_path)
                staged_by_target[str(target_path.resolve(strict=False))] = stage_path
                journal_entries.append({"target": str(target_path), "stage": str(stage_path)})
            if validate_staged is not None:
                validate_staged(staged_by_target)
            promote_restore_entries(db_path, journal_entries)
        except StorageRecoveryError as exc:
            raise BackupError(str(exc)) from None
        except Exception:
            journal_path = restore_journal_path(db_path)
            if not journal_path.exists():
                for staged_path in staged_paths:
                    try:
                        _remove_restore_path(staged_path)
                    except OSError:
                        pass
            raise BackupError(
                "Unable to stage restore; existing targets were not changed "
                f"({type(exc).__name__})."
            ) from None

    def restore_backup(
        self,
        backup_path: Path,
        target_db_path: Path | None = None,
        target_vector_dir: Path | None = None,
        target_kg_path: Path | None = None,
        confirm_overwrite: bool = False,
        override_key: str | None = None,
        allow_external_dependencies: bool = False,
        target_source_dirs: dict[str, Path] | None = None,
    ) -> dict[str, Any]:
        recover_interrupted_restore(self.db_path)
        with storage_snapshot_lock(self.db_path):
            return self._restore_backup_locked(
                backup_path=backup_path,
                target_db_path=target_db_path,
                target_vector_dir=target_vector_dir,
                target_kg_path=target_kg_path,
                confirm_overwrite=confirm_overwrite,
                override_key=override_key,
                allow_external_dependencies=allow_external_dependencies,
                target_source_dirs=target_source_dirs,
            )

    def _restore_backup_locked(
        self,
        backup_path: Path,
        target_db_path: Path | None,
        target_vector_dir: Path | None,
        target_kg_path: Path | None,
        confirm_overwrite: bool,
        override_key: str | None,
        allow_external_dependencies: bool,
        target_source_dirs: dict[str, Path] | None,
    ) -> dict[str, Any]:
        dst_db = Path(target_db_path or self.db_path)
        dst_vec = Path(target_vector_dir or self.vector_dir)
        if target_kg_path is None:
            try:
                dst_kg = dst_vec / self.kg_path.relative_to(self.vector_dir)
            except ValueError:
                dst_kg = self.kg_path
        else:
            dst_kg = Path(target_kg_path)
        restore_source_dirs = (
            self.source_dirs
            if target_source_dirs is None
            else {name: Path(path) for name, path in target_source_dirs.items()}
        )
        if set(restore_source_dirs) != _SOURCE_ROOTS:
            raise BackupError("target_source_dirs must define uploaded_docs, government_docs, and processed.")

        manifest, archive_bytes, archive_files, legacy_format, has_inventory = self._decode_backup(
            backup_path,
            override_key,
        )
        with tempfile.TemporaryDirectory() as tmp_str:
            extract_dir = Path(tmp_str)
            _extract_validated_archive(archive_bytes, extract_dir)
            complete, dependencies, inventory_entries = _validate_extracted_archive(
                extract_dir,
                manifest,
                archive_files,
                has_inventory,
                self.source_dirs,
            )
            if dependencies and not allow_external_dependencies:
                raise BackupError(
                    "This backup has external recovery dependencies. Verify them and retry with "
                    "allow_external_dependencies=True: " + "; ".join(dependencies)
                )

            extracted_vector_dir = extract_dir / "vectorstore"
            extracted_vector_dir.mkdir(parents=True, exist_ok=True)
            source_root = extract_dir / "sources"
            target_pairs: list[tuple[Path, Path]] = [
                (extract_dir / "lifeguard.db", dst_db),
                (extracted_vector_dir, dst_vec),
            ]
            try:
                graph_relative = dst_kg.resolve(strict=False).relative_to(dst_vec.resolve(strict=False))
            except ValueError:
                graph_relative = None
            if graph_relative is None or graph_relative != Path("knowledge_graph.json"):
                archived_graph = extracted_vector_dir / "knowledge_graph.json"
                if archived_graph.is_file():
                    target_pairs.append((archived_graph, dst_kg))

            if complete:
                for root_name in sorted(_SOURCE_ROOTS):
                    source_root.joinpath(root_name).mkdir(parents=True, exist_ok=True)
                    target_pairs.append(
                        (source_root / root_name, restore_source_dirs[root_name])
                    )

            unique_targets: dict[str, tuple[Path, Path]] = {}
            for source_path, target_path in target_pairs:
                normalized_target = str(Path(target_path).resolve(strict=False)).casefold()
                if normalized_target in unique_targets:
                    raise BackupError("Restore target paths overlap; provide distinct targets.")
                unique_targets[normalized_target] = (source_path, Path(target_path))
            target_pairs = list(unique_targets.values())
            if any(target.exists() or target.is_symlink() for _, target in target_pairs) and not confirm_overwrite:
                raise BackupError(
                    "One or more restore targets already exist; pass confirm_overwrite=True to explicitly authorize overwrite."
                )

            inventory_by_path = {item["path"]: item for item in inventory_entries}

            def validate_staged(staged_by_target: dict[str, Path]) -> None:
                staged_db = staged_by_target[str(dst_db.resolve(strict=False))]
                staged_vector = staged_by_target[str(dst_vec.resolve(strict=False))]
                staged_sources = (
                    {
                        name: staged_by_target[str(restore_source_dirs[name].resolve(strict=False))]
                        for name in _SOURCE_ROOTS
                    }
                    if complete
                    else {name: source_root / name for name in _SOURCE_ROOTS}
                )
                _validate_recovery_paths(staged_db, staged_vector, staged_sources, inventory_by_path)

                for archive_name, record in inventory_by_path.items():
                    parts = PurePosixPath(archive_name).parts
                    if parts[0] == "lifeguard.db":
                        staged_file = staged_db
                    elif parts[0] == "vectorstore":
                        staged_file = staged_vector.joinpath(*parts[1:])
                    elif parts[0] == "sources":
                        staged_file = staged_sources[parts[1]].joinpath(*parts[2:])
                    else:
                        raise BackupError("Recovery inventory contains an unsupported target path.")
                    size, digest = _hash_file(staged_file)
                    if size != record["size_bytes"] or digest != record["sha256"]:
                        raise BackupError("A staged restore target differs from its verified archive content.")

            self._stage_and_promote_targets(self.db_path, target_pairs, validate_staged)

        return {
            "restored": True,
            "target_db_path": str(dst_db),
            "integrity_check": "ok",
            "legacy_format": legacy_format,
            "format_version": manifest.get("format_version", 1),
            "recovery_complete": complete,
            "external_dependencies": dependencies,
        }
