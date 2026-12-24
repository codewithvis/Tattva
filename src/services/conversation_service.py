"""
Conversation Service (Phase 5).

Wraps `ConversationDatabase` with strict authenticated `user_id` and `tenant_id` scoping.
"""
from __future__ import annotations

from typing import Any

from src.database import ConversationDatabase


class ConversationService:
    """Framework-independent service for user-scoped conversations and messages."""

    def __init__(self, db: ConversationDatabase) -> None:
        self.db = db

    def create_conversation(
        self,
        user_id: str,
        title: str = "New Conversation",
        tenant_id: str = "",
    ) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        conv_id = self.db.create_conversation(title=title, user_id=user_id)
        if tenant_id:
            with self.db._connect() as conn:
                conn.execute(
                    "UPDATE conversations SET tenant_id = ? WHERE id = ? AND user_id = ?",
                    (tenant_id, conv_id, user_id),
                )
                conn.commit()
        return self.get_conversation(conv_id=conv_id, user_id=user_id)

    def list_conversations(
        self, user_id: str, limit: int = 50, tenant_id: str = ""
    ) -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        if not tenant_id:
            return self.db.list_conversations(limit=limit, user_id=user_id)
        with self.db._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, tenant_id, title, created_at, updated_at
                FROM conversations
                WHERE user_id = ? AND (tenant_id = '' OR tenant_id = ?)
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (user_id, tenant_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_conversation(self, conv_id: str, user_id: str, tenant_id: str = "") -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT id, title, user_id, tenant_id, created_at, updated_at FROM conversations WHERE id = ?",
                (conv_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Conversation {conv_id} not found")
        if row["user_id"] != user_id:
            raise PermissionError("Not authorized to access this conversation")
        if tenant_id and row["tenant_id"] and row["tenant_id"] != tenant_id:
            raise PermissionError("Not authorized to access this tenant conversation")
        return dict(row)

    def get_messages(self, conv_id: str, user_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        self.get_conversation(conv_id=conv_id, user_id=user_id, tenant_id=tenant_id)
        return self.db.get_messages(conversation_id=conv_id, user_id=user_id)

    def add_message(
        self,
        conv_id: str,
        user_id: str,
        role: str,
        content: str,
        citations: list[dict[str, Any]] | None = None,
        tenant_id: str = "",
    ) -> int:
        self.get_conversation(conv_id=conv_id, user_id=user_id, tenant_id=tenant_id)
        return self.db.add_message(
            conversation_id=conv_id,
            role=role,
            content=content,
            citations=citations,
            user_id=user_id,
        )

    def delete_conversation(self, conv_id: str, user_id: str, tenant_id: str = "") -> bool:
        self.get_conversation(conv_id=conv_id, user_id=user_id, tenant_id=tenant_id)
        self.db.delete_conversation(conversation_id=conv_id, user_id=user_id)
        return True
