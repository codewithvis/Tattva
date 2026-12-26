"""
Document Ingestion Script for Tattva.

Reads official government PDFs from `data/government_docs/`, extracts text
with page numbers, chunks it, generates SentenceTransformer embeddings, and
saves the FAISS vector database to `vectorstore/`.

Usage:
    python scripts/ingest_documents.py
    python scripts/ingest_documents.py --rebuild
"""

import argparse
import json
import os
import sys
from pathlib import Path

# Ensure project root is on sys.path when run as `python scripts/ingest_documents.py`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import Config
from src.auth import AuthManager
from src.database import ConversationDatabase
from src.document_loader import load_directory_pdfs
from src.embeddings import EmbeddingManager
from src.text_chunker import chunk_pages
from src.storage_coordinator import storage_mutation
from src.vector_store import FAISSVectorStore


def load_metadata_manifest(docs_dir: Path) -> dict[str, dict[str, str]]:
    """
    Load optional `metadata.json` from `data/government_docs/` if present.
    Maps filename -> {document_name, source_url, government_department, topic}.
    """
    manifest_path = docs_dir / "metadata.json"
    if not manifest_path.exists():
        return {}
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"[WARN] Could not read metadata.json: {exc}")
        return {}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Ingest official government PDFs into the Tattva FAISS index."
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Clear existing vector store and re-index all documents (requires admin credentials).",
    )
    parser.add_argument("--admin-user", default=os.getenv("ADMIN_USERNAME", ""))
    parser.add_argument("--admin-pass", default=os.getenv("ADMIN_PASSWORD", ""))
    args = parser.parse_args()

    with storage_mutation(Config.SQLITE_DB_PATH, "official_document_reindex"):
        return _run_ingestion(args)


def _run_ingestion(args: argparse.Namespace) -> int:
    Config.ensure_directories()
    docs_dir = Config.GOVERNMENT_DOCS_DIR
    print(f"Scanning directory: {docs_dir}")

    metadata_map = load_metadata_manifest(docs_dir)
    results = load_directory_pdfs(
        directory=docs_dir,
        source_type="official",
        metadata_map=metadata_map,
    )

    if not results:
        print(
            f"[INFO] No PDF files found in {docs_dir}. "
            "Place official government PDFs there and re-run."
        )
        return 0

    vector_store = FAISSVectorStore(
        store_dir=Config.VECTORSTORE_DIR,
        embedding_model=Config.EMBEDDING_MODEL,
    )
    if args.rebuild:
        print("Authenticating administrator for vector store rebuild...")
        db = ConversationDatabase(db_path=Config.SQLITE_DB_PATH)
        auth = AuthManager(db)
        token, _ = auth.authenticate_user(args.admin_user, args.admin_pass)
        vector_store.clear(auth_manager=auth, session_token=token)
        auth.logout_session(token)
    else:
        vector_store.load()

    embedder = EmbeddingManager(model_name=Config.EMBEDDING_MODEL)

    total_added = 0
    errors = 0

    for res in results:
        if not res.success:
            print(f"[ERROR] {res.file_name}: {res.error_message}")
            errors += 1
            continue

        file_hash = res.pages[0].file_hash
        if vector_store.has_file_hash(file_hash):
            print(f"[SKIP] {res.file_name} (already indexed)")
            continue

        chunks = chunk_pages(res.pages)
        if not chunks:
            print(f"[WARN] {res.file_name}: extracted text produced 0 chunks.")
            continue

        embeddings = embedder.embed_texts([c.text for c in chunks])
        added = vector_store.add_chunks(chunks, embeddings, skip_duplicates=True)
        total_added += added
        print(
            f"[OK] {res.file_name}: {res.total_pages} page(s) -> {added} chunk(s) indexed."
        )

    if total_added > 0 or not vector_store.is_empty():
        vector_store.save()
        print(
            f"\nDone! Added {total_added} new chunk(s). "
            f"Total chunks in FAISS: {vector_store.total_chunks}."
        )
    else:
        print("\nNo chunks were indexed.")

    return 1 if errors > 0 and total_added == 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
