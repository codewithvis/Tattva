"""
Hardened Authentication & Session Management for Tattva.

Provides:
- User registration & login
- PBKDF2-HMAC-SHA256 password hashing (600,000 iterations per OWASP)
- Transparent rehash-on-login for legacy lower-iteration hashes
- Constant-time verification + timing-safe dummy check for unknown users
- Login rate limiting (lockout after 5 failed attempts)
- Server-side session validation, expiration, logout & password-change revocation
- Administrator role verification
"""

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from src.database import ConversationDatabase

OWASP_PBKDF2_ITERATIONS = 600_000
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15

# Precomputed dummy hash to equalize timing when username does not exist
_DUMMY_HASH = (
    f"pbkdf2_sha256${OWASP_PBKDF2_ITERATIONS}$"
    f"{'0' * 32}${'0' * 64}"
)


class AuthError(Exception):
    """Raised on authentication, rate-limit, or session validation failure."""


def hash_password(password: str, iterations: int = OWASP_PBKDF2_ITERATIONS) -> str:
    """Hash a password with a 16-byte random salt using PBKDF2-HMAC-SHA256."""
    if not password or len(password) < 6:
        raise AuthError("Password must be at least 6 characters long.")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
    )
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    if not password or not stored_hash or "$" not in stored_hash:
        return False
    try:
        algo, iter_str, salt, expected_hex = stored_hash.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def _hash_iterations(stored_hash: str) -> int:
    try:
        return int(stored_hash.split("$", 3)[1])
    except Exception:
        return 0


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class AuthManager:
    """Manages users, rate-limiting, and server-side validated sessions in SQLite."""

    DEFAULT_SESSION_TTL_HOURS = 12

    def __init__(self, db: ConversationDatabase) -> None:
        self.db = db

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def register_user(
        self,
        username: str,
        password: str,
        display_name: str = "",
        role: str = "citizen",
    ) -> dict:
        """Register a new account with a securely hashed password."""
        clean_user = (username or "").strip().lower()
        if len(clean_user) < 3 or not clean_user.replace("_", "").replace("-", "").isalnum():
            raise AuthError(
                "Username must be at least 3 alphanumeric characters (letters, digits, _, -)."
            )
        if role not in ("citizen", "admin"):
            raise AuthError("Invalid role.")

        pw_hash = hash_password(password)
        user_id = str(uuid.uuid4())
        disp = (display_name or clean_user).strip()
        now_iso = self._now().isoformat()

        with self.db._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM users WHERE username = ?;", (clean_user,)
            ).fetchone()
            if existing is not None:
                raise AuthError(f"Username '{clean_user}' is already registered.")

            conn.execute(
                """
                INSERT INTO users (id, username, display_name, role, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (user_id, clean_user, disp, role, pw_hash, now_iso),
            )

        return {
            "id": user_id,
            "username": clean_user,
            "display_name": disp,
            "role": role,
        }

    def _check_rate_limit(self, conn, clean_user: str, now: datetime) -> None:
        row = conn.execute(
            "SELECT failed_count, locked_until FROM login_attempts WHERE username = ?;",
            (clean_user,),
        ).fetchone()
        if row and row["locked_until"]:
            locked_until = datetime.fromisoformat(row["locked_until"])
            if locked_until > now:
                raise AuthError(
                    "Too many failed login attempts. Account is temporarily locked; please try again later."
                )

    def _record_failed_attempt(self, conn, clean_user: str, now: datetime) -> None:
        row = conn.execute(
            "SELECT failed_count FROM login_attempts WHERE username = ?;",
            (clean_user,),
        ).fetchone()
        new_count = (row["failed_count"] if row else 0) + 1
        locked_until = ""
        if new_count >= MAX_FAILED_LOGINS:
            locked_until = (now + timedelta(minutes=LOCKOUT_MINUTES)).isoformat()
        conn.execute(
            """
            INSERT INTO login_attempts (username, failed_count, locked_until, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                failed_count = excluded.failed_count,
                locked_until = excluded.locked_until,
                updated_at = excluded.updated_at;
            """,
            (clean_user, new_count, locked_until, now.isoformat()),
        )

    def _clear_failed_attempts(self, conn, clean_user: str) -> None:
        conn.execute("DELETE FROM login_attempts WHERE username = ?;", (clean_user,))

    def authenticate_user(
        self, username: str, password: str, ttl_hours: int = DEFAULT_SESSION_TTL_HOURS
    ) -> tuple[str, dict]:
        """Verify credentials (with rate limiting & rehash-on-login) and issue a session token."""
        clean_user = (username or "").strip().lower()
        now = self._now()
        auth_failed = False

        with self.db._connect() as conn:
            self._check_rate_limit(conn, clean_user, now)
            row = conn.execute(
                "SELECT id, username, display_name, role, password_hash FROM users WHERE username = ?;",
                (clean_user,),
            ).fetchone()

            if row is None:
                # Constant-time dummy check to prevent user enumeration via timing
                verify_password(password, _DUMMY_HASH)
                self._record_failed_attempt(conn, clean_user, now)
                auth_failed = True
            elif not verify_password(password, row["password_hash"]):
                self._record_failed_attempt(conn, clean_user, now)
                auth_failed = True
            else:
                self._clear_failed_attempts(conn, clean_user)

                # Transparently upgrade legacy lower-iteration hashes on successful login
                if _hash_iterations(row["password_hash"]) < OWASP_PBKDF2_ITERATIONS:
                    upgraded_hash = hash_password(password, OWASP_PBKDF2_ITERATIONS)
                    conn.execute(
                        "UPDATE users SET password_hash = ? WHERE id = ?;",
                        (upgraded_hash, row["id"]),
                    )

                raw_token = secrets.token_urlsafe(32)
                token_hash = _hash_token(raw_token)
                expires_at = now + timedelta(hours=ttl_hours)
                conn.execute(
                    """
                    INSERT INTO sessions (token_hash, user_id, created_at, expires_at, revoked)
                    VALUES (?, ?, ?, ?, 0);
                    """,
                    (token_hash, row["id"], now.isoformat(), expires_at.isoformat()),
                )

        if auth_failed:
            raise AuthError("Invalid username or password.")

        return raw_token, {
            "id": row["id"],
            "username": row["username"],
            "display_name": row["display_name"],
            "role": row["role"],
        }

    def validate_session(self, raw_token: str) -> dict:
        """Validate a session token on the server and return the trusted user record."""
        if not raw_token or not isinstance(raw_token, str):
            raise AuthError("Authentication required: missing session token.")

        token_hash = _hash_token(raw_token)
        now = self._now()

        with self.db._connect() as conn:
            row = conn.execute(
                """
                SELECT s.token_hash, s.expires_at, s.revoked,
                       u.id, u.username, u.display_name, u.role
                FROM sessions s
                JOIN users u ON s.user_id = u.id
                WHERE s.token_hash = ?;
                """,
                (token_hash,),
            ).fetchone()

            if row is None or row["revoked"] == 1:
                raise AuthError("Session is invalid or has been logged out.")

            expires_at = datetime.fromisoformat(row["expires_at"])
            is_expired = expires_at <= now
            if is_expired:
                conn.execute(
                    "UPDATE sessions SET revoked = 1 WHERE token_hash = ?;",
                    (token_hash,),
                )

        if is_expired:
            raise AuthError("Session has expired. Please log in again.")

        return {
            "id": row["id"],
            "username": row["username"],
            "display_name": row["display_name"],
            "role": row["role"],
        }

    def rotate_session(self, raw_token: str, ttl_hours: int = 12) -> tuple[str, dict]:
        """Atomically revoke the active session token and issue a new one (prevents concurrent replay)."""
        user = self.validate_session(raw_token)
        now = datetime.now(timezone.utc)
        new_raw_token = secrets.token_urlsafe(32)
        new_token_hash = _hash_token(new_raw_token)
        old_token_hash = _hash_token(raw_token)
        expires_at = now + timedelta(hours=ttl_hours)
        with self.db._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute(
                "UPDATE sessions SET revoked = 1 WHERE token_hash = ? AND revoked = 0;",
                (old_token_hash,),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise AuthError("Session has already been rotated or revoked.")
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, created_at, expires_at, revoked)
                VALUES (?, ?, ?, ?, 0);
                """,
                (new_token_hash, user["id"], now.isoformat(), expires_at.isoformat()),
            )
        return new_raw_token, user

    def require_admin(self, raw_token: str) -> dict:
        """Validate session and enforce server-side administrator role."""
        user = self.validate_session(raw_token)
        if user.get("role") != "admin":
            raise PermissionError("Administrator privileges required for this operation.")
        return user

    def change_password(
        self, raw_token: str, current_password: str, new_password: str
    ) -> None:
        """Change password for authenticated user and revoke all active sessions."""
        user = self.validate_session(raw_token)
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT password_hash FROM users WHERE id = ?;", (user["id"],)
            ).fetchone()
            if row is None or not verify_password(current_password, row["password_hash"]):
                raise AuthError("Current password is incorrect.")

            new_hash = hash_password(new_password, OWASP_PBKDF2_ITERATIONS)
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?;",
                (new_hash, user["id"]),
            )
            # Revoke all existing sessions on password change
            conn.execute(
                "UPDATE sessions SET revoked = 1 WHERE user_id = ?;",
                (user["id"],),
            )

    def logout_session(self, raw_token: str) -> None:
        """Revoke an active session token immediately."""
        if not raw_token:
            return
        token_hash = _hash_token(raw_token)
        with self.db._connect() as conn:
            conn.execute(
                "UPDATE sessions SET revoked = 1 WHERE token_hash = ?;",
                (token_hash,),
            )
