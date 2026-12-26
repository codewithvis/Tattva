"""Cross-store snapshot coordination and crash-recoverable restore promotion."""
from __future__ import annotations

import json
import os
import shutil
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from src.utils import interprocess_lock

_JOURNAL_VERSION = 1


class StorageRecoveryError(RuntimeError):
    """Raised when persisted storage is not safe to open or snapshot."""


def storage_lock_path(db_path: Path) -> Path:
    return Path(db_path).parent / ".tattva-storage.lock"


def mutation_marker_path(db_path: Path) -> Path:
    return Path(db_path).parent / ".tattva-mutation-in-progress.json"


def restore_journal_path(db_path: Path) -> Path:
    return Path(db_path).parent / ".tattva-restore-journal.json"


@contextmanager
def storage_snapshot_lock(db_path: Path) -> Iterator[None]:
    """Serialize cross-process snapshots and coordinated document mutations."""
    with interprocess_lock(storage_lock_path(db_path), timeout_seconds=120.0):
        yield


def _write_json_durable(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temp_path, "xb") as file_obj:
            file_obj.write(json.dumps(payload, sort_keys=True).encode("utf-8"))
            file_obj.flush()
            os.fsync(file_obj.fileno())
        os.replace(temp_path, path)
        if os.name != "nt":
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        temp_path.unlink(missing_ok=True)


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def ensure_storage_ready(db_path: Path) -> None:
    marker = mutation_marker_path(db_path)
    if marker.exists():
        raise StorageRecoveryError(
            "A cross-store document mutation was interrupted. Restore a verified backup "
            "or complete operator recovery before opening application storage."
        )


@contextmanager
def storage_mutation(db_path: Path, operation: str) -> Iterator[None]:
    """Mark a coordinated mutation so a process crash cannot yield a trusted snapshot."""
    with storage_snapshot_lock(db_path):
        ensure_storage_ready(db_path)
        marker = mutation_marker_path(db_path)
        _write_json_durable(
            marker,
            {
                "version": 1,
                "operation": operation,
                "started_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        try:
            yield
        except BaseException:
            raise
        else:
            marker.unlink(missing_ok=True)


def _validate_journal(db_path: Path, journal: Any) -> list[dict[str, Any]]:
    if (
        not isinstance(journal, dict)
        or journal.get("version") != _JOURNAL_VERSION
        or journal.get("state") not in ("prepared", "promoting", "committed")
        or not isinstance(journal.get("entries"), list)
        or not 1 <= len(journal["entries"]) <= 16
    ):
        raise StorageRecoveryError("Restore journal is invalid; storage requires operator recovery.")

    entries: list[dict[str, Any]] = []
    for item in journal["entries"]:
        if not isinstance(item, dict) or type(item.get("had_previous")) is not bool:
            raise StorageRecoveryError("Restore journal entry is invalid; storage requires operator recovery.")
        values: dict[str, Path] = {}
        for name in ("target", "stage", "previous"):
            raw_path = item.get(name)
            if not isinstance(raw_path, str) or not Path(raw_path).is_absolute():
                raise StorageRecoveryError("Restore journal path is invalid; storage requires operator recovery.")
            values[name] = Path(raw_path)
        target = values["target"]
        if values["stage"].parent != target.parent or values["previous"].parent != target.parent:
            raise StorageRecoveryError("Restore journal path is invalid; storage requires operator recovery.")
        if not values["stage"].name.startswith(f".{target.name}.restore-stage-"):
            raise StorageRecoveryError("Restore journal stage path is invalid; storage requires operator recovery.")
        if not values["previous"].name.startswith(f".{target.name}.restore-previous-"):
            raise StorageRecoveryError("Restore journal previous path is invalid; storage requires operator recovery.")
        entries.append({**values, "had_previous": item["had_previous"]})
    return entries


def _rollback_restore_entries(entries: list[dict[str, Any]]) -> None:
    failures: list[str] = []
    for entry in reversed(entries):
        target: Path = entry["target"]
        stage: Path = entry["stage"]
        previous: Path = entry["previous"]
        try:
            if previous.exists() or previous.is_symlink():
                _remove_path(target)
                os.replace(previous, target)
            elif not entry["had_previous"]:
                _remove_path(target)
            _remove_path(stage)
        except OSError:
            failures.append(target.name)
    if failures:
        raise StorageRecoveryError(
            "Restore rollback could not complete for one or more targets; preserve the "
            "restore journal and recovery paths for operator action."
        )


def recover_interrupted_restore(db_path: Path) -> str:
    """Roll back an incomplete restore or finish cleanup after a durable commit."""
    journal_path = restore_journal_path(db_path)
    with storage_snapshot_lock(db_path):
        if not journal_path.exists():
            return "none"
        try:
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise StorageRecoveryError(
                "Restore journal is unreadable; application storage remains closed for operator recovery."
            ) from None
        entries = _validate_journal(db_path, journal)
        state = journal["state"]
        if state == "committed":
            for entry in entries:
                _remove_path(entry["previous"])
                _remove_path(entry["stage"])
            result = "committed"
        else:
            _rollback_restore_entries(entries)
            result = "rolled_back"
        journal_path.unlink(missing_ok=True)
        mutation_marker_path(db_path).unlink(missing_ok=True)
        return result


def promote_restore_entries(db_path: Path, entries: list[dict[str, Any]]) -> None:
    """Promote staged paths with a durable rollback journal; caller holds storage lock."""
    journal_path = restore_journal_path(db_path)
    if journal_path.exists():
        raise StorageRecoveryError("An earlier restore journal must be recovered before promotion.")

    prepared: list[dict[str, Any]] = []
    for entry in entries:
        target = Path(entry["target"])
        stage = Path(entry["stage"])
        token = uuid.uuid4().hex
        previous = target.with_name(f".{target.name}.restore-previous-{token}")
        if not stage.exists() and not stage.is_symlink():
            raise StorageRecoveryError("A staged restore target is missing before promotion.")
        prepared.append(
            {
                "target": str(target.resolve(strict=False)),
                "stage": str(stage.resolve(strict=False)),
                "previous": str(previous.resolve(strict=False)),
                "had_previous": target.exists() or target.is_symlink(),
            }
        )

    journal: dict[str, Any] = {
        "version": _JOURNAL_VERSION,
        "state": "prepared",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "entries": prepared,
    }
    _write_json_durable(journal_path, journal)
    try:
        journal["state"] = "promoting"
        _write_json_durable(journal_path, journal)
        for entry in prepared:
            target = Path(entry["target"])
            stage = Path(entry["stage"])
            previous = Path(entry["previous"])
            if entry["had_previous"]:
                os.replace(target, previous)
            os.replace(stage, target)
        journal["state"] = "committed"
        _write_json_durable(journal_path, journal)
    except Exception:
        try:
            _rollback_restore_entries(_validate_journal(db_path, journal))
            journal_path.unlink(missing_ok=True)
        except StorageRecoveryError:
            raise
        raise StorageRecoveryError(
            "Restore promotion failed; prior targets were restored from the durable journal."
        ) from None

    for entry in prepared:
        _remove_path(Path(entry["previous"]))
        _remove_path(Path(entry["stage"]))
    journal_path.unlink(missing_ok=True)
    mutation_marker_path(db_path).unlink(missing_ok=True)