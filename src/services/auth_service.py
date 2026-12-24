"""
Authentication and Tenant Context Service (Phase 5).

Wraps `src/auth.py` (`AuthManager`) and manages personal/workspace tenant
membership in SQLite (`tenants`, `tenant_members`).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from src.auth import AuthError, AuthManager
from src.database import ConversationDatabase


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AuthService:
    """Framework-independent authentication and tenant-context service."""

    def __init__(self, db: ConversationDatabase, auth_manager: AuthManager | None = None) -> None:
        self.db = db
        self.auth = auth_manager or AuthManager(db)

    def ensure_personal_tenant(self, user_id: str, display_name: str = "") -> str:
        """Ensure the user has a personal tenant and membership record; return `tenant_id`."""
        tenant_id = f"tenant-{user_id}"
        now = _now_iso()
        with self.db._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO tenants (id, name, tenant_type, owner_user_id, created_at, updated_at)
                VALUES (?, ?, 'personal', ?, ?, ?)
                """,
                (tenant_id, display_name or f"Personal ({user_id})", user_id, now, now),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO tenant_members (tenant_id, user_id, role, created_at)
                VALUES (?, ?, 'owner', ?)
                """,
                (tenant_id, user_id, now),
            )
            conn.execute(
                """
                UPDATE users SET tenant_id = ?
                WHERE id = ? AND (tenant_id IS NULL OR tenant_id = '')
                """,
                (tenant_id, user_id),
            )
            conn.commit()
        return tenant_id

    def verify_tenant_membership(self, user_id: str, tenant_id: str) -> bool:
        """Verify server-side that `user_id` is a member of `tenant_id`."""
        if not user_id or not tenant_id:
            return False
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM tenant_members WHERE tenant_id = ? AND user_id = ?",
                (tenant_id, user_id),
            ).fetchone()
        return row is not None

    def _enrich_user(self, user: dict[str, Any]) -> dict[str, Any]:
        uid = user.get("user_id") or user["id"]
        tenant_id = self.ensure_personal_tenant(
            uid, user.get("display_name") or user.get("username", "")
        )
        if not self.verify_tenant_membership(uid, tenant_id):
            raise PermissionError("User is not an authorized member of this tenant")
        enriched = dict(user)
        enriched["user_id"] = uid
        enriched["tenant_id"] = tenant_id
        return enriched

    def register(self, username: str, password: str, display_name: str = "") -> dict[str, Any]:
        """Register a new standard citizen user and provision their personal tenant."""
        user = self.auth.register_user(
            username=username,
            password=password,
            display_name=display_name,
            role="citizen",
        )
        return self._enrich_user(user)

    def login(self, username: str, password: str, ttl_hours: int = 12) -> dict[str, Any]:
        """Authenticate credentials and return `{access_token, token_type, expires_in_hours, user}`."""
        raw_token, user = self.auth.authenticate_user(
            username=username,
            password=password,
            ttl_hours=ttl_hours,
        )
        enriched = self._enrich_user(user)
        return {
            "access_token": raw_token,
            "token_type": "bearer",
            "expires_in_hours": ttl_hours,
            "user": enriched,
        }

    def validate_session(self, raw_token: str) -> dict[str, Any]:
        """Validate a server-side session token and return user + tenant context."""
        user = self.auth.validate_session(raw_token)
        return self._enrich_user(user)

    def require_admin(self, raw_token: str) -> dict[str, Any]:
        """Validate an administrator session token."""
        user = self.auth.require_admin(raw_token)
        return self._enrich_user(user)

    def logout(self, raw_token: str) -> bool:
        """Invalidate the server-side session token."""
        return self.auth.logout_session(raw_token)

    def refresh_session(self, raw_token: str, ttl_hours: int = 12) -> dict[str, Any]:
        """
        Rotate an active session token safely.

        Note: TATTVA uses server-side SHA-256 hashed session tokens without separate
        long-lived refresh tokens; rotation issues a new session token and revokes
        the previous token atomically.
        """
        new_token, user = self.auth.rotate_session(raw_token, ttl_hours=ttl_hours)
        enriched = self._enrich_user(user)
        return {
            "access_token": new_token,
            "token_type": "bearer",
            "expires_in_hours": ttl_hours,
            "user": enriched,
        }

    def change_password(
        self,
        raw_token: str,
        current_password: str,
        new_password: str,
    ) -> None:
        """Change the authenticated user's password and revoke all existing sessions."""
        self.auth.change_password(
            raw_token=raw_token,
            current_password=current_password,
            new_password=new_password,
        )

    @staticmethod
    def AuthErrorClass() -> type[AuthError]:
        return AuthError
