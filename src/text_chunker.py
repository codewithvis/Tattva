"""
Text Chunker for Tattva (Phase 3).

Splits extracted PDF pages into overlapping semantic chunks (default ~700 chars)
while respecting paragraph, line, and sentence boundaries and preserving metadata.
"""

from dataclasses import dataclass

from config import Config
from src.document_loader import PageDocument


@dataclass
class DocumentChunk:
    """A text chunk ready for embedding and vector indexing."""

    chunk_id: str
    text: str
    document_name: str
    page_number: int
    chunk_index: int
    file_name: str
    file_hash: str
    doc_id: str = ""
    source_type: str = "official"
    source_url: str = ""
    government_department: str = ""
    topic: str = ""

    def to_metadata(self) -> dict:
        """Return a serializable metadata dictionary for storage."""
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "text": self.text,
            "document_name": self.document_name,
            "page_number": self.page_number,
            "chunk_index": self.chunk_index,
            "file_name": self.file_name,
            "file_hash": self.file_hash,
            "source_type": self.source_type,
            "source_url": self.source_url,
            "government_department": self.government_department,
            "topic": self.topic,
        }


def _find_split_point(text: str, start: int, max_end: int) -> int:
    """
    Find the best natural boundary before `max_end` to avoid breaking
    sentences or words arbitrarily.
    """
    if max_end >= len(text):
        return len(text)

    window = text[start:max_end]
    min_acceptable = max(1, len(window) // 2)

    # 1. Prefer paragraph break (\n\n)
    para_idx = window.rfind("\n\n")
    if para_idx >= min_acceptable:
        return start + para_idx + 2

    # 2. Next prefer single newline (\n)
    line_idx = window.rfind("\n")
    if line_idx >= min_acceptable:
        return start + line_idx + 1

    # 3. Next prefer sentence end (. ! ?)
    for sep in (". ", "? ", "! "):
        sent_idx = window.rfind(sep)
        if sent_idx >= min_acceptable:
            return start + sent_idx + len(sep)

    # 4. Next prefer word boundary (space)
    space_idx = window.rfind(" ")
    if space_idx >= min_acceptable:
        return start + space_idx + 1

    # 5. Fallback to hard split at max_end
    return max_end


def chunk_text(
    text: str,
    chunk_size: int = Config.CHUNK_SIZE,
    chunk_overlap: int = Config.CHUNK_OVERLAP,
) -> list[str]:
    """
    Split a string into overlapping chunks of roughly `chunk_size` characters.
    """
    text = text.strip()
    if not text:
        return []

    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive.")
    if chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise ValueError("chunk_overlap must be >= 0 and < chunk_size.")

    if len(text) <= chunk_size:
        return [text]

    chunks: list[str] = []
    start = 0
    text_len = len(text)

    while start < text_len:
        max_end = min(start + chunk_size, text_len)
        end = _find_split_point(text, start, max_end)

        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)

        if end >= text_len:
            break

        # Advance start while keeping overlap, ensuring forward progress
        next_start = max(end - chunk_overlap, start + 1)
        # Snap next_start forward to a space if we landed mid-word
        if next_start < text_len and text[next_start - 1] not in (" ", "\n"):
            space_pos = text.find(" ", next_start)
            if space_pos != -1 and space_pos < end:
                next_start = space_pos + 1
        start = next_start

    return chunks


def chunk_pages(
    pages: list[PageDocument],
    chunk_size: int = Config.CHUNK_SIZE,
    chunk_overlap: int = Config.CHUNK_OVERLAP,
) -> list[DocumentChunk]:
    """
    Convert a list of PageDocument objects into DocumentChunk objects
    with preserved metadata.
    """
    all_chunks: list[DocumentChunk] = []

    for page in pages:
        text_pieces = chunk_text(
            page.text, chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )
        for idx, piece in enumerate(text_pieces):
            chunk_id = f"{page.file_hash[:12]}_p{page.page_number}_c{idx}"
            all_chunks.append(
                DocumentChunk(
                    chunk_id=chunk_id,
                    text=piece,
                    document_name=page.document_name,
                    page_number=page.page_number,
                    chunk_index=idx,
                    file_name=page.file_name,
                    file_hash=page.file_hash,
                    source_type=page.source_type,
                    source_url=page.source_url,
                    government_department=page.government_department,
                    topic=page.topic,
                )
            )

    return all_chunks
