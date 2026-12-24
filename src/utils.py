"""
Utility functions for Tattva.

Provides text cleaning, file hashing (for duplicate detection),
PDF file validation, and safe metadata helpers.
"""

from contextlib import contextmanager
import hashlib
import os
import re
import threading
import time
from pathlib import Path
from typing import Iterator

_LOCAL_LOCKS_GUARD = threading.Lock()
_LOCAL_PATH_LOCKS: dict[Path, threading.Lock] = {}


@contextmanager
def interprocess_lock(lock_path: Path, timeout_seconds: float = 10.0) -> Iterator[None]:
    """
    Cross-thread and cross-process file lock using OS-native locking
    (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX) combined with a
    per-path `threading.Lock` for intra-process threads.
    """
    resolved = Path(lock_path).resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    with _LOCAL_LOCKS_GUARD:
        if resolved not in _LOCAL_PATH_LOCKS:
            _LOCAL_PATH_LOCKS[resolved] = threading.Lock()
        thread_lock = _LOCAL_PATH_LOCKS[resolved]

    with thread_lock:
        fh = open(resolved, "a+b")
        acquired = False
        deadline = time.monotonic() + timeout_seconds
        try:
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for lock: {resolved}")
                    time.sleep(0.01)
            yield
        finally:
            if acquired:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()


def clean_text(text: str) -> str:
    """
    Clean extracted PDF text while preserving paragraph breaks.

    - Normalizes line endings
    - Fixes hyphenated line breaks (e.g., "appli-\ncation" -> "application")
    - Collapses excessive spaces/tabs on a line
    - Preserves double newlines as paragraph separators
    """
    if not text:
        return ""

    # Normalize Windows/Mac line endings to Unix
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Remove null bytes or non-printable control characters (keep \n and \t)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)

    # Rejoin words split across lines with a hyphen
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)

    # Collapse multiple horizontal spaces/tabs into a single space
    text = re.sub(r"[ \t]+", " ", text)

    # Trim whitespace around newlines
    text = re.sub(r" *\n *", "\n", text)

    # Collapse 3+ consecutive newlines into 2 newlines (paragraph break)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


def compute_file_hash(file_path: Path) -> str:
    """Return the SHA-256 hex digest of a file for duplicate detection."""
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def validate_pdf_file(
    file_path: Path, max_size_bytes: int = 10 * 1024 * 1024
) -> tuple[bool, str]:
    """
    Validate that a file exists, is a PDF, is within size limits,
    and starts with the `%PDF` magic header.

    Returns:
        (is_valid, error_message)
    """
    if not file_path.exists() or not file_path.is_file():
        return False, f"File not found: {file_path.name}"

    if file_path.suffix.lower() != ".pdf":
        return False, f"Unsupported file type '{file_path.suffix}'. Only .pdf files are allowed."

    file_size = file_path.stat().st_size
    if file_size == 0:
        return False, f"File '{file_path.name}' is empty (0 bytes)."

    if file_size > max_size_bytes:
        max_mb = max_size_bytes / (1024 * 1024)
        return (
            False,
            f"File '{file_path.name}' exceeds the maximum allowed size of {max_mb:.1f} MB.",
        )

    try:
        with open(file_path, "rb") as f:
            header = f.read(5)
        if not header.startswith(b"%PDF"):
            return False, f"File '{file_path.name}' does not have a valid PDF header."
    except OSError as exc:
        return False, f"Unable to read '{file_path.name}': {exc}"

    return True, ""


def format_file_size(num_bytes: int) -> str:
    """Format byte count as a human-readable string."""
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024:
            return f"{num_bytes:.1f} {unit}" if unit != "B" else f"{num_bytes} B"
        num_bytes /= 1024
    return f"{num_bytes:.1f} TB"


def format_document_name(filename: str) -> str:
    """Convert a filename like 'pan_card_guidelines.pdf' to 'Pan Card Guidelines'."""
    stem = Path(filename).stem
    cleaned = re.sub(r"[_\-]+", " ", stem).strip()
    return cleaned.title() if cleaned else filename
