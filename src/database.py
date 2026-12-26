"""
SQLite Conversation History Storage for Tattva (Phase 12 + Security Hardening).

Persists chat conversations, user messages, assistant responses, and citations
in a local SQLite database with strict user_id ownership enforcement and
deterministic connection closing.
"""

from contextlib import contextmanager
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from config import Config
from src.migrations import run_migrations
from src.storage_coordinator import ensure_storage_ready, recover_interrupted_restore


class ConversationDatabase:
    """Manages SQLite persistence for conversations and messages."""

    def __init__(self, db_path: Path = Config.SQLITE_DB_PATH) -> None:
        self.db_path = Path(db_path)
        recover_interrupted_restore(self.db_path)
        ensure_storage_ready(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open a SQLite connection, commit/rollback, and always close it."""
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        """Enable WAL mode and apply versioned SQLite schema migrations."""
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            run_migrations(conn)

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _assert_conversation_owner(
        self, conn: sqlite3.Connection, conversation_id: str, user_id: str
    ) -> None:
        row = conn.execute(
            "SELECT user_id FROM conversations WHERE id = ?;",
            (conversation_id,),
        ).fetchone()
        if row is not None and (row["user_id"] or Config.DEFAULT_USER_ID) != user_id:
            raise PermissionError(
                "Access denied: conversation belongs to a different user."
            )

    def create_conversation(
        self, title: str = "New Chat", user_id: str = Config.DEFAULT_USER_ID
    ) -> str:
        """Create a new conversation owned by `user_id` and return its ID."""
        conv_id = str(uuid.uuid4())
        now = self._now_iso()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (conv_id, user_id, title, now, now),
            )
        return conv_id

    def list_conversations(
        self, limit: int = 30, user_id: str = Config.DEFAULT_USER_ID
    ) -> list[dict]:
        """Return recent conversations owned by `user_id`."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, title, created_at, updated_at
                FROM conversations
                WHERE user_id = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_conversation_title(
        self,
        conversation_id: str,
        title: str,
        user_id: str = Config.DEFAULT_USER_ID,
    ) -> None:
        """Update the title of an existing conversation owned by `user_id`."""
        clean_title = (title or "New Chat").strip()[:60]
        with self._connect() as conn:
            self._assert_conversation_owner(conn, conversation_id, user_id)
            conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                (clean_title, self._now_iso(), conversation_id, user_id),
            )

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        citations: Optional[list[dict]] = None,
        user_id: str = Config.DEFAULT_USER_ID,
    ) -> int:
        """Save a user or assistant message to a conversation owned by `user_id` and return its ID."""
        now = self._now_iso()
        citations_json = json.dumps(citations or [], ensure_ascii=False)
        with self._connect() as conn:
            self._assert_conversation_owner(conn, conversation_id, user_id)
            cur = conn.execute(
                """
                INSERT INTO messages (conversation_id, role, content, citations_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (conversation_id, role, content, citations_json, now),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ? AND user_id = ?",
                (now, conversation_id, user_id),
            )
            return int(cur.lastrowid)

    def get_messages(
        self, conversation_id: str, user_id: str = Config.DEFAULT_USER_ID
    ) -> list[dict]:
        """Retrieve all messages for a conversation owned by `user_id`."""
        with self._connect() as conn:
            self._assert_conversation_owner(conn, conversation_id, user_id)
            rows = conn.execute(
                """
                SELECT id, role, content, citations_json, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY id ASC
                """,
                (conversation_id,),
            ).fetchall()

        messages: list[dict] = []
        for row in rows:
            citations = []
            try:
                citations = json.loads(row["citations_json"] or "[]")
            except json.JSONDecodeError:
                citations = []
            messages.append(
                {
                    "id": row["id"],
                    "role": row["role"],
                    "content": row["content"],
                    "citations": citations,
                    "created_at": row["created_at"],
                }
            )
        return messages

    def delete_conversation(
        self, conversation_id: str, user_id: str = Config.DEFAULT_USER_ID
    ) -> None:
        """Delete a conversation owned by `user_id` and its messages."""
        with self._connect() as conn:
            self._assert_conversation_owner(conn, conversation_id, user_id)
            conn.execute(
                "DELETE FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, user_id),
            )

    def clear_all_conversations(self, user_id: str = Config.DEFAULT_USER_ID) -> None:
        """Delete all conversations and messages owned by `user_id`."""
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM conversations WHERE user_id = ?",
                (user_id,),
            )
