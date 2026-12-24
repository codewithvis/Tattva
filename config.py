"""
Configuration module for TATTVA — Personal Intelligence OS.
("Understand Everything That Matters.")

Loads environment variables from `.env` (if present) and defines all
configurable paths, model settings, chunking parameters, and retrieval
thresholds in one place so business logic stays separate from configuration.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Base directory of the LifeGuard-AI project
BASE_DIR = Path(__file__).resolve().parent

# Load environment variables from .env file in the project root
load_dotenv(dotenv_path=BASE_DIR / ".env")


class Config:
    """Central configuration class for Tattva."""

    # -------------------------------------------------------------------------
    # Directory & File Paths
    # -------------------------------------------------------------------------
    BASE_DIR: Path = BASE_DIR
    DATA_DIR: Path = Path(os.getenv("DATA_DIR", BASE_DIR / "data"))
    GOVERNMENT_DOCS_DIR: Path = Path(
        os.getenv("GOVERNMENT_DOCS_DIR", DATA_DIR / "government_docs")
    )
    UPLOADED_DOCS_DIR: Path = Path(
        os.getenv("UPLOADED_DOCS_DIR", DATA_DIR / "uploaded_docs")
    )
    PROCESSED_DATA_DIR: Path = Path(
        os.getenv("PROCESSED_DATA_DIR", DATA_DIR / "processed")
    )
    VECTORSTORE_DIR: Path = Path(
        os.getenv("VECTORSTORE_DIR", BASE_DIR / "vectorstore")
    )
    DATABASE_DIR: Path = Path(
        os.getenv("DATABASE_DIR", BASE_DIR / "database")
    )
    SQLITE_DB_PATH: Path = Path(
        os.getenv("SQLITE_DB_PATH", DATABASE_DIR / "lifeguard.db")
    )

    # -------------------------------------------------------------------------
    # LLM Configuration
    # -------------------------------------------------------------------------
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "gemini").lower()
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    LLM_TEMPERATURE: float = float(os.getenv("LLM_TEMPERATURE", "0.2"))
    LLM_MAX_OUTPUT_TOKENS: int = int(os.getenv("LLM_MAX_OUTPUT_TOKENS", "1500"))

    # -------------------------------------------------------------------------
    # Embedding Configuration
    # -------------------------------------------------------------------------
    EMBEDDING_BACKEND: str = os.getenv("EMBEDDING_BACKEND", "auto").lower()
    EMBEDDING_MODEL: str = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
    GEMINI_EMBEDDING_MODEL: str = os.getenv(
        "GEMINI_EMBEDDING_MODEL", "gemini-embedding-001"
    )
    VECTOR_BACKEND: str = os.getenv("VECTOR_BACKEND", "auto").lower()
    DEFAULT_USER_ID: str = os.getenv("DEFAULT_USER_ID", "local-user")

    # -------------------------------------------------------------------------
    # Text Chunking Configuration (500-800 chars recommended)
    # -------------------------------------------------------------------------
    CHUNK_SIZE: int = int(os.getenv("CHUNK_SIZE", "700"))
    CHUNK_OVERLAP: int = int(os.getenv("CHUNK_OVERLAP", "120"))

    # -------------------------------------------------------------------------
    # Retrieval Configuration
    # -------------------------------------------------------------------------
    TOP_K_RESULTS: int = int(os.getenv("TOP_K_RESULTS", "4"))
    # Cosine similarity threshold in [0.0, 1.0]; chunks below this are filtered out
    RELEVANCE_THRESHOLD: float = float(os.getenv("RELEVANCE_THRESHOLD", "0.35"))

    # -------------------------------------------------------------------------
    # PDF Upload Security & Validation
    # -------------------------------------------------------------------------
    MAX_UPLOAD_SIZE_MB: int = int(os.getenv("MAX_UPLOAD_SIZE_MB", "10"))
    MAX_UPLOAD_SIZE_BYTES: int = MAX_UPLOAD_SIZE_MB * 1024 * 1024
    ALLOWED_EXTENSIONS: tuple[str, ...] = (".pdf",)

    @classmethod
    def ensure_directories(cls) -> None:
        """Create required application directories if they do not exist."""
        for directory in (
            cls.GOVERNMENT_DOCS_DIR,
            cls.UPLOADED_DOCS_DIR,
            cls.PROCESSED_DATA_DIR,
            cls.VECTORSTORE_DIR,
            cls.DATABASE_DIR,
        ):
            directory.mkdir(parents=True, exist_ok=True)
