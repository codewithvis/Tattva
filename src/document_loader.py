"""
PDF Document Loader for Tattva (Phase 2).

Reads PDF files, extracts text page-by-page while preserving page numbers
and document metadata, and reports empty, corrupted, or scanned PDFs clearly.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from config import Config
from src.utils import (
    clean_text,
    compute_file_hash,
    format_document_name,
    validate_pdf_file,
)


@dataclass
class PageDocument:
    """Represents extracted text and metadata for a single PDF page."""

    text: str
    document_name: str
    page_number: int
    file_name: str
    file_hash: str
    source_type: str = "official"  # "official" or "user_uploaded"
    source_url: str = ""
    government_department: str = ""
    topic: str = ""


@dataclass
class DocumentLoadResult:
    """Result of loading a single PDF file."""

    file_name: str
    success: bool
    pages: list[PageDocument] = field(default_factory=list)
    total_pages: int = 0
    error_message: str = ""
    is_scanned: bool = False


def load_pdf_file(
    file_path: Path,
    source_type: str = "official",
    metadata_overrides: Optional[dict[str, str]] = None,
    max_size_bytes: int = Config.MAX_UPLOAD_SIZE_BYTES,
) -> DocumentLoadResult:
    """
    Load and extract text from a single PDF file.

    Args:
        file_path: Path to the PDF file.
        source_type: Either 'official' (for data/government_docs) or 'user_uploaded'.
        metadata_overrides: Optional dict with document_name, source_url,
                            government_department, or topic.
        max_size_bytes: Maximum allowed file size in bytes.

    Returns:
        DocumentLoadResult containing extracted PageDocument objects or an error.
    """
    file_path = Path(file_path)
    is_valid, validation_error = validate_pdf_file(file_path, max_size_bytes)
    if not is_valid:
        return DocumentLoadResult(
            file_name=file_path.name,
            success=False,
            error_message=validation_error,
        )

    overrides = metadata_overrides or {}
    doc_name = overrides.get("document_name") or format_document_name(file_path.name)
    source_url = overrides.get("source_url", "")
    department = overrides.get("government_department", "")
    topic = overrides.get("topic", "")

    try:
        file_hash = compute_file_hash(file_path)
        reader = PdfReader(str(file_path))

        if reader.is_encrypted:
            try:
                # Attempt empty password decrypt for read-protected PDFs
                decrypt_status = reader.decrypt("")
                if decrypt_status == 0:
                    return DocumentLoadResult(
                        file_name=file_path.name,
                        success=False,
                        error_message=(
                            f"PDF '{file_path.name}' is password-protected and cannot be read."
                        ),
                    )
            except Exception:
                return DocumentLoadResult(
                    file_name=file_path.name,
                    success=False,
                    error_message=(
                        f"PDF '{file_path.name}' is encrypted and cannot be read."
                    ),
                )

        total_pages = len(reader.pages)
        if total_pages == 0:
            return DocumentLoadResult(
                file_name=file_path.name,
                success=False,
                total_pages=0,
                error_message=f"PDF '{file_path.name}' contains 0 pages.",
            )

        extracted_pages: list[PageDocument] = []
        for idx, page in enumerate(reader.pages, start=1):
            raw_text = page.extract_text() or ""
            cleaned = clean_text(raw_text)
            if cleaned:
                extracted_pages.append(
                    PageDocument(
                        text=cleaned,
                        document_name=doc_name,
                        page_number=idx,
                        file_name=file_path.name,
                        file_hash=file_hash,
                        source_type=source_type,
                        source_url=source_url,
                        government_department=department,
                        topic=topic,
                    )
                )

        if not extracted_pages:
            return DocumentLoadResult(
                file_name=file_path.name,
                success=False,
                total_pages=total_pages,
                is_scanned=True,
                error_message=(
                    f"No selectable text could be extracted from '{file_path.name}' "
                    f"({total_pages} page(s)). It appears to be a scanned or image-only PDF. "
                    "OCR support is not included in this initial version."
                ),
            )

        return DocumentLoadResult(
            file_name=file_path.name,
            success=True,
            pages=extracted_pages,
            total_pages=total_pages,
        )

    except PdfReadError as exc:
        return DocumentLoadResult(
            file_name=file_path.name,
            success=False,
            error_message=f"Corrupted or unreadable PDF '{file_path.name}': {exc}",
        )
    except Exception as exc:
        return DocumentLoadResult(
            file_name=file_path.name,
            success=False,
            error_message=f"Unexpected error reading '{file_path.name}': {exc}",
        )


def load_directory_pdfs(
    directory: Path,
    source_type: str = "official",
    metadata_map: Optional[dict[str, dict[str, str]]] = None,
) -> list[DocumentLoadResult]:
    """
    Load all PDF files in a directory.

    Args:
        directory: Directory containing PDF files.
        source_type: 'official' or 'user_uploaded'.
        metadata_map: Optional mapping from filename -> metadata dict.

    Returns:
        List of DocumentLoadResult for each PDF found.
    """
    directory = Path(directory)
    if not directory.exists():
        return []

    pdf_files = sorted(directory.glob("*.pdf"))
    metadata_map = metadata_map or {}
    results: list[DocumentLoadResult] = []

    for pdf_path in pdf_files:
        overrides = metadata_map.get(pdf_path.name, {})
        results.append(
            load_pdf_file(
                file_path=pdf_path,
                source_type=source_type,
                metadata_overrides=overrides,
            )
        )

    return results
