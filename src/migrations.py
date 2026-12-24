"""
Versioned SQLite Schema Migrations for Tattva (Phase B).

Ensures backward-compatible schema evolution without losing existing
conversations or messages.
"""

import sqlite3
from datetime import datetime, timezone


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table});").fetchall()
    return any(row[1] == column for row in rows)


def _migration_001_baseline(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            citations_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            FOREIGN KEY (conversation_id)
                REFERENCES conversations(id)
                ON DELETE CASCADE
        );
        """
    )


def _migration_002_platform_tables(conn: sqlite3.Connection) -> None:
    # Users table for tenant isolation & auth
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            display_name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'citizen',
            password_hash TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO users (id, username, display_name, role, created_at)
        VALUES ('local-user', 'local', 'Local Citizen', 'citizen', ?);
        """,
        (_now_iso(),),
    )

    # Extend conversations with nullable user_id and situation_id
    if not _column_exists(conn, "conversations", "user_id"):
        conn.execute("ALTER TABLE conversations ADD COLUMN user_id TEXT DEFAULT 'local-user';")
    if not _column_exists(conn, "conversations", "situation_id"):
        conn.execute("ALTER TABLE conversations ADD COLUMN situation_id TEXT;")

    # Document registry (public vs private vs org, authority, effective/expiry dates)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL DEFAULT 'local-user',
            scope TEXT NOT NULL DEFAULT 'public',
            source_type TEXT NOT NULL DEFAULT 'official',
            document_name TEXT NOT NULL,
            file_name TEXT NOT NULL,
            file_hash TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'general',
            jurisdiction TEXT NOT NULL DEFAULT 'India',
            government_department TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            authority_level INTEGER NOT NULL DEFAULT 2,
            effective_date TEXT DEFAULT '',
            expiry_date TEXT DEFAULT '',
            version TEXT NOT NULL DEFAULT '1.0',
            supersedes_doc_id TEXT DEFAULT '',
            extracted_summary TEXT DEFAULT '',
            extracted_facts_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_documents_scope_owner ON documents(scope, owner_id);"
    )

    # Situations (real-life situation state)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS situations (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'local-user',
            title TEXT NOT NULL,
            intent TEXT NOT NULL DEFAULT '',
            jurisdiction TEXT NOT NULL DEFAULT '',
            deadline TEXT NOT NULL DEFAULT '',
            urgency TEXT NOT NULL DEFAULT 'normal',
            status TEXT NOT NULL DEFAULT 'active',
            state_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_situations_user_status ON situations(user_id, status);"
    )

    # Permissioned user memory (separate from factual evidence)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memories (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'local-user',
            category TEXT NOT NULL DEFAULT 'context',
            content TEXT NOT NULL,
            importance REAL NOT NULL DEFAULT 0.5,
            consent_granted INTEGER NOT NULL DEFAULT 1,
            retention_days INTEGER NOT NULL DEFAULT 365,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    # Action workflows & tasks
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS workflows (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'local-user',
            situation_id TEXT DEFAULT '',
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS workflow_tasks (
            id TEXT PRIMARY KEY,
            workflow_id TEXT NOT NULL,
            step_order INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            priority TEXT NOT NULL DEFAULT 'medium',
            due_date TEXT DEFAULT '',
            dependencies_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'pending',
            requires_approval INTEGER NOT NULL DEFAULT 0,
            approved_by_user INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (workflow_id) REFERENCES workflows(id) ON DELETE CASCADE
        );
        """
    )

    # Proactive notifications & reminders
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT 'local-user',
            notif_type TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            due_date TEXT DEFAULT '',
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        """
    )

    # Security & action audit log
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL DEFAULT 'local-user',
            action TEXT NOT NULL,
            resource_type TEXT NOT NULL,
            resource_id TEXT NOT NULL DEFAULT '',
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        """
    )


def _migration_003_auth_sessions(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);"
    )


def _migration_004_login_rate_limiting(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS login_attempts (
            username TEXT PRIMARY KEY,
            failed_count INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT DEFAULT '',
            updated_at TEXT NOT NULL
        );
        """
    )


def _migration_005_lineage_and_evidence_lifecycle(conn: sqlite3.Connection) -> None:
    # Document lineage mapping: tracks every derived record back to its source document
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS document_lineage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            doc_id TEXT NOT NULL,
            derived_type TEXT NOT NULL,
            derived_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, doc_id, derived_type, derived_id)
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lineage_user_doc ON document_lineage(user_id, doc_id);"
    )

    # Extend documents with evidence lifecycle fields
    for col, col_def in (
        ("publication_date", "TEXT DEFAULT ''"),
        ("amendment_date", "TEXT DEFAULT ''"),
        ("issuing_authority", "TEXT DEFAULT ''"),
        ("supersedes_reference", "TEXT DEFAULT ''"),
    ):
        if not _column_exists(conn, "documents", col):
            conn.execute(f"ALTER TABLE documents ADD COLUMN {col} {col_def};")

    # Add nullable source_doc_id to derived tables for direct provenance
    for tbl in ("situations", "memories", "workflows", "notifications", "messages"):
        if not _column_exists(conn, tbl, "source_doc_id"):
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN source_doc_id TEXT DEFAULT '';")


def _migration_006_generalized_lineage_graph(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lineage_edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_id TEXT NOT NULL,
            derived_type TEXT NOT NULL,
            derived_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, source_type, source_id, derived_type, derived_id)
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lineage_edges_source ON lineage_edges(user_id, source_type, source_id);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lineage_edges_derived ON lineage_edges(user_id, derived_type, derived_id);"
    )


def _migration_007_derived_segments(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS derived_segments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            source_doc_id TEXT NOT NULL,
            derived_type TEXT NOT NULL,
            derived_id TEXT NOT NULL,
            segment_text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, source_doc_id, derived_type, derived_id, segment_text)
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_derived_segments_lookup ON derived_segments(user_id, source_doc_id);"
    )


def rollback_migration_006(conn: sqlite3.Connection) -> bool:
    """
    Safely reverse Migration 6 (`generalized_lineage_edges`) on a database copy
    without touching any user data in conversations, messages, documents, or other tables.
    Returns True if Migration 6 was present and rolled back.
    """
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 6;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP INDEX IF EXISTS idx_lineage_edges_source;")
    conn.execute("DROP INDEX IF EXISTS idx_lineage_edges_derived;")
    conn.execute("DROP TABLE IF EXISTS lineage_edges;")
    conn.execute("DELETE FROM schema_migrations WHERE version = 6;")
    conn.commit()
    return True


def _migration_008_pending_lineage(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pending_lineage (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pending_lineage_user_status ON pending_lineage(user_id, status);"
    )


def rollback_migration_007(conn: sqlite3.Connection) -> bool:
    """Safely reverse Migration 7 (`derived_segments`) without touching user data."""
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 7;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP INDEX IF EXISTS idx_derived_segments_lookup;")
    conn.execute("DROP TABLE IF EXISTS derived_segments;")
    conn.execute("DELETE FROM schema_migrations WHERE version = 7;")
    conn.commit()
    return True


def rollback_migration_008(conn: sqlite3.Connection) -> bool:
    """Safely reverse Migration 8 (`pending_lineage`) without touching user data."""
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 8;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP INDEX IF EXISTS idx_pending_lineage_user_status;")
    conn.execute("DROP TABLE IF EXISTS pending_lineage;")
    conn.execute("DELETE FROM schema_migrations WHERE version = 8;")
    conn.commit()
    return True


def _migration_009_tenants_and_background_jobs(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tenants (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            tenant_type TEXT NOT NULL DEFAULT 'personal',
            owner_user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tenant_members (
            tenant_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'owner',
            created_at TEXT NOT NULL,
            PRIMARY KEY (tenant_id, user_id)
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tenant_members_user ON tenant_members(user_id);"
    )

    for table in ("users", "documents", "conversations"):
        if not _column_exists(conn, table, "tenant_id"):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN tenant_id TEXT DEFAULT '';")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS background_jobs (
            id TEXT PRIMARY KEY,
            job_type TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            payload_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT NOT NULL DEFAULT '{}',
            error_message TEXT DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT DEFAULT '',
            completed_at TEXT DEFAULT ''
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_owner_status ON background_jobs(owner_id, status);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_idempotency ON background_jobs(owner_id, job_type, idempotency_key);"
    )


def rollback_migration_009(conn: sqlite3.Connection) -> bool:
    """Safely reverse Migration 9 (`tenants`, `tenant_members`, `background_jobs`) without touching user data."""
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 9;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP INDEX IF EXISTS idx_background_jobs_idempotency;")
    conn.execute("DROP INDEX IF EXISTS idx_background_jobs_owner_status;")
    conn.execute("DROP TABLE IF EXISTS background_jobs;")
    conn.execute("DROP INDEX IF EXISTS idx_tenant_members_user;")
    conn.execute("DROP TABLE IF EXISTS tenant_members;")
    conn.execute("DROP TABLE IF EXISTS tenants;")
    conn.execute("DELETE FROM schema_migrations WHERE version = 9;")
    conn.commit()
    return True


def _migration_010_contextual_memory_and_context_graph(conn: sqlite3.Connection) -> None:
    memory_columns = [
        ("tenant_id", "TEXT DEFAULT ''"),
        ("memory_type", "TEXT NOT NULL DEFAULT 'explicit'"),
        ("governance_status", "TEXT NOT NULL DEFAULT 'confirmed'"),
        ("confidence", "REAL NOT NULL DEFAULT 1.0"),
        ("attributes_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("source_type", "TEXT NOT NULL DEFAULT 'user'"),
        ("source_ref", "TEXT NOT NULL DEFAULT ''"),
        ("observed_at", "TEXT DEFAULT ''"),
        ("valid_from", "TEXT DEFAULT ''"),
        ("valid_until", "TEXT DEFAULT ''"),
        ("last_confirmed_at", "TEXT DEFAULT ''"),
        ("sensitivity", "TEXT NOT NULL DEFAULT 'standard'"),
        ("access_scope", "TEXT NOT NULL DEFAULT 'personal'"),
        ("superseded_by", "TEXT DEFAULT ''"),
    ]
    for col_name, col_def in memory_columns:
        if not _column_exists(conn, "memories", col_name):
            conn.execute(f"ALTER TABLE memories ADD COLUMN {col_name} {col_def};")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_memories_owner_status ON memories(user_id, governance_status);"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_memories_scope_tenant ON memories(access_scope, tenant_id);"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS resource_permissions (
            id TEXT PRIMARY KEY,
            resource_type TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT '',
            principal_id TEXT NOT NULL,
            permission TEXT NOT NULL DEFAULT 'read',
            created_at TEXT NOT NULL,
            UNIQUE(resource_type, resource_id, principal_id)
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_resource_permissions_lookup ON resource_permissions(resource_type, resource_id, principal_id);"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS personal_context_edges (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT '',
            access_scope TEXT NOT NULL DEFAULT 'personal',
            subject_type TEXT NOT NULL,
            subject_name TEXT NOT NULL,
            predicate TEXT NOT NULL,
            object_type TEXT NOT NULL,
            object_name TEXT NOT NULL,
            provenance_type TEXT NOT NULL DEFAULT 'user',
            provenance_id TEXT NOT NULL DEFAULT '',
            valid_from TEXT DEFAULT '',
            valid_until TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_personal_context_edges_owner ON personal_context_edges(owner_id, status);"
    )


def rollback_migration_010(conn: sqlite3.Connection) -> bool:
    """Safely reverse Migration 10 (`resource_permissions`, `personal_context_edges`, memory indexes) while preserving user data."""
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 10;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP INDEX IF EXISTS idx_personal_context_edges_owner;")
    conn.execute("DROP TABLE IF EXISTS personal_context_edges;")
    conn.execute("DROP INDEX IF EXISTS idx_resource_permissions_lookup;")
    conn.execute("DROP TABLE IF EXISTS resource_permissions;")
    conn.execute("DROP INDEX IF EXISTS idx_memories_scope_tenant;")
    conn.execute("DROP INDEX IF EXISTS idx_memories_owner_status;")
    conn.execute("DELETE FROM schema_migrations WHERE version = 10;")
    conn.commit()
    return True


def _migration_011_action_center_and_notifications(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS action_requests (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT '',
            action_type TEXT NOT NULL,
            risk_level INTEGER NOT NULL DEFAULT 1,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            evidence_json TEXT NOT NULL DEFAULT '[]',
            data_shared_json TEXT NOT NULL DEFAULT '[]',
            reversible INTEGER NOT NULL DEFAULT 1,
            parameters_json TEXT NOT NULL DEFAULT '{}',
            params_hash TEXT NOT NULL,
            approval_status TEXT NOT NULL DEFAULT 'pending',
            approved_by TEXT DEFAULT '',
            approved_at TEXT DEFAULT '',
            approval_expires_at TEXT DEFAULT '',
            execution_status TEXT NOT NULL DEFAULT 'not_started',
            scheduled_for TEXT DEFAULT '',
            idempotency_key TEXT DEFAULT '',
            job_id TEXT DEFAULT '',
            result_json TEXT NOT NULL DEFAULT '{}',
            error_message TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_action_requests_owner ON action_requests(owner_id, approval_status, execution_status);"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_preferences (
            user_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL DEFAULT '',
            proactive_enabled INTEGER NOT NULL DEFAULT 1,
            quiet_hours_start TEXT DEFAULT '',
            quiet_hours_end TEXT DEFAULT '',
            max_daily_notifications INTEGER NOT NULL DEFAULT 10,
            updated_at TEXT NOT NULL
        );
        """
    )

    notif_cols = [
        ("tenant_id", "TEXT DEFAULT ''"),
        ("status", "TEXT NOT NULL DEFAULT 'unread'"),
        ("snoozed_until", "TEXT DEFAULT ''"),
        ("dedup_key", "TEXT DEFAULT ''"),
        ("action_id", "TEXT DEFAULT ''"),
        ("source_evidence", "TEXT DEFAULT ''"),
    ]
    for col_name, col_def in notif_cols:
        if not _column_exists(conn, "notifications", col_name):
            conn.execute(f"ALTER TABLE notifications ADD COLUMN {col_name} {col_def};")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_notifications_dedup ON notifications(user_id, dedup_key);"
    )


def rollback_migration_011(conn: sqlite3.Connection) -> bool:
    """Safely reverse Migration 11 (`action_requests`, `notification_preferences`, notification indexes)."""
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 11;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP INDEX IF EXISTS idx_notifications_dedup;")
    conn.execute("DROP TABLE IF EXISTS notification_preferences;")
    conn.execute("DROP INDEX IF EXISTS idx_action_requests_owner;")
    conn.execute("DROP TABLE IF EXISTS action_requests;")
    conn.execute("DELETE FROM schema_migrations WHERE version = 11;")
    conn.commit()
    return True


def _migration_012_ops_reliability_correlation_and_feedback(conn: sqlite3.Connection) -> None:
    for tbl in ("audit_logs", "background_jobs"):
        if not _column_exists(conn, tbl, "correlation_id"):
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN correlation_id TEXT DEFAULT '';")

    for tbl in ("workflows", "situations"):
        if not _column_exists(conn, tbl, "tenant_id"):
            conn.execute(f"ALTER TABLE {tbl} ADD COLUMN tenant_id TEXT DEFAULT '';")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_logs_user_corr ON audit_logs(user_id, correlation_id);"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS recommendation_feedback (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT '',
            recommendation_key TEXT NOT NULL,
            decision TEXT NOT NULL,
            reason TEXT DEFAULT '',
            evidence_hash TEXT DEFAULT '',
            suppress_until TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, recommendation_key)
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_rec_feedback_user ON recommendation_feedback(user_id, recommendation_key);"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_daily_counts (
            user_id TEXT NOT NULL,
            date_utc TEXT NOT NULL,
            sent_count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, date_utc)
        );
        """
    )


def rollback_migration_012(conn: sqlite3.Connection) -> bool:
    """Safely reverse Migration 12 (`recommendation_feedback`, `notification_daily_counts`, indexes)."""
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 12;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP TABLE IF EXISTS notification_daily_counts;")
    conn.execute("DROP INDEX IF EXISTS idx_rec_feedback_user;")
    conn.execute("DROP TABLE IF EXISTS recommendation_feedback;")
    conn.execute("DROP INDEX IF EXISTS idx_audit_logs_user_corr;")
    conn.execute("DELETE FROM schema_migrations WHERE version = 12;")
    conn.commit()
    return True


def _migration_013_worker_leases_scheduler_and_connectors(conn: sqlite3.Connection) -> None:
    job_cols = [
        ("worker_id", "TEXT DEFAULT ''"),
        ("lease_expires_at", "TEXT DEFAULT ''"),
        ("next_retry_at", "TEXT DEFAULT ''"),
        ("fencing_token", "INTEGER NOT NULL DEFAULT 0"),
    ]
    for col_name, col_def in job_cols:
        if not _column_exists(conn, "background_jobs", col_name):
            conn.execute(f"ALTER TABLE background_jobs ADD COLUMN {col_name} {col_def};")

    if not _column_exists(conn, "users", "timezone"):
        conn.execute("ALTER TABLE users ADD COLUMN timezone TEXT DEFAULT 'UTC';")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_lease ON background_jobs(status, lease_expires_at, next_retry_at);"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scheduler_state (
            id TEXT PRIMARY KEY,
            last_tick_at TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'idle',
            last_error TEXT DEFAULT '',
            due_claimed_count INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS connector_accounts (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT '',
            connector_type TEXT NOT NULL,
            display_name TEXT NOT NULL,
            endpoint_url TEXT NOT NULL DEFAULT '',
            scopes_json TEXT NOT NULL DEFAULT '[]',
            encrypted_secret TEXT NOT NULL DEFAULT '',
            key_version INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'connected',
            last_health_at TEXT DEFAULT '',
            last_health_error TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_connector_accounts_owner ON connector_accounts(owner_id, tenant_id, status);"
    )


def rollback_migration_013(conn: sqlite3.Connection) -> bool:
    """
    Safely reverse Migration 13 (`connector_accounts`, `scheduler_state`, indexes,
    and added `background_jobs`/`users` columns via SQLite >= 3.35 DROP COLUMN).
    """
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 13;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP INDEX IF EXISTS idx_connector_accounts_owner;")
    conn.execute("DROP TABLE IF EXISTS connector_accounts;")
    conn.execute("DROP TABLE IF EXISTS scheduler_state;")
    conn.execute("DROP INDEX IF EXISTS idx_background_jobs_lease;")

    for col_name in ("fencing_token", "next_retry_at", "lease_expires_at", "worker_id"):
        if _column_exists(conn, "background_jobs", col_name):
            conn.execute(f"ALTER TABLE background_jobs DROP COLUMN {col_name};")
    if _column_exists(conn, "users", "timezone"):
        conn.execute("ALTER TABLE users DROP COLUMN timezone;")

    conn.execute("DELETE FROM schema_migrations WHERE version = 13;")
    conn.commit()
    return True


def _migration_014_trusted_integrations_and_governed_autonomy(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS webhook_receipts (
            id TEXT PRIMARY KEY,
            connector_id TEXT NOT NULL,
            action_id TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT '',
            external_ref TEXT NOT NULL,
            event_id TEXT NOT NULL,
            outcome TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            received_at TEXT NOT NULL,
            UNIQUE(connector_id, event_id)
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_webhook_receipts_action ON webhook_receipts(action_id, owner_id);"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS autonomy_policies (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL DEFAULT '',
            action_type TEXT NOT NULL,
            resource_scope TEXT NOT NULL DEFAULT '*',
            max_risk_level INTEGER NOT NULL DEFAULT 1 CHECK(max_risk_level >= 0 AND max_risk_level <= 1),
            max_daily_executions INTEGER NOT NULL DEFAULT 5 CHECK(max_daily_executions >= 1),
            max_daily_spend REAL NOT NULL DEFAULT 0.0 CHECK(max_daily_spend >= 0.0),
            expires_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_autonomy_policies_owner ON autonomy_policies(owner_id, tenant_id, status);"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS autonomy_daily_usage (
            policy_id TEXT NOT NULL,
            date_utc TEXT NOT NULL,
            exec_count INTEGER NOT NULL DEFAULT 0,
            spend_amount REAL NOT NULL DEFAULT 0.0,
            PRIMARY KEY (policy_id, date_utc)
        );
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS autonomy_quota_reservations (
            action_id TEXT PRIMARY KEY,
            policy_id TEXT NOT NULL,
            date_utc TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS autonomy_kill_switch (
            scope_key TEXT PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 0,
            updated_by TEXT DEFAULT '',
            updated_at TEXT NOT NULL
        );
        """
    )

    for col_name, col_def in (
        ("revoked_at", "TEXT DEFAULT ''"),
        ("credential_expires_at", "TEXT DEFAULT ''"),
    ):
        if not _column_exists(conn, "connector_accounts", col_name):
            conn.execute(f"ALTER TABLE connector_accounts ADD COLUMN {col_name} {col_def};")

    for col_name, col_def in (
        ("recommendation_id", "TEXT DEFAULT ''"),
        ("autonomy_policy_id", "TEXT DEFAULT ''"),
    ):
        if not _column_exists(conn, "action_requests", col_name):
            conn.execute(f"ALTER TABLE action_requests ADD COLUMN {col_name} {col_def};")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_action_requests_rec ON action_requests(owner_id, recommendation_id);"
    )


def rollback_migration_014(conn: sqlite3.Connection) -> bool:
    """Safely reverse Migration 14 while preserving Phase 0–13 data."""
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 14;"
    ).fetchone()
    if applied is None:
        return False

    conn.execute("DROP INDEX IF EXISTS idx_action_requests_rec;")
    for col_name in ("autonomy_policy_id", "recommendation_id"):
        if _column_exists(conn, "action_requests", col_name):
            conn.execute(f"ALTER TABLE action_requests DROP COLUMN {col_name};")
    for col_name in ("credential_expires_at", "revoked_at"):
        if _column_exists(conn, "connector_accounts", col_name):
            conn.execute(f"ALTER TABLE connector_accounts DROP COLUMN {col_name};")

    conn.execute("DROP TABLE IF EXISTS autonomy_kill_switch;")
    conn.execute("DROP TABLE IF EXISTS autonomy_quota_reservations;")
    conn.execute("DROP TABLE IF EXISTS autonomy_daily_usage;")
    conn.execute("DROP INDEX IF EXISTS idx_autonomy_policies_owner;")
    conn.execute("DROP TABLE IF EXISTS autonomy_policies;")
    conn.execute("DROP INDEX IF EXISTS idx_webhook_receipts_action;")
    conn.execute("DROP TABLE IF EXISTS webhook_receipts;")
    conn.execute("DELETE FROM schema_migrations WHERE version = 14;")
    conn.commit()
    return True


def _migration_015_separate_inbound_receipt_secrets(conn: sqlite3.Connection) -> None:
    """Phase 12 P2: Separate inbound receipt verification secret + dual-key rotation grace period."""
    for col_name, col_def in (
        ("encrypted_receipt_secret", "TEXT NOT NULL DEFAULT ''"),
        ("previous_encrypted_receipt_secret", "TEXT NOT NULL DEFAULT ''"),
        ("receipt_secret_grace_until", "TEXT NOT NULL DEFAULT ''"),
        ("receipt_key_version", "INTEGER NOT NULL DEFAULT 1"),
    ):
        if not _column_exists(conn, "connector_accounts", col_name):
            conn.execute(f"ALTER TABLE connector_accounts ADD COLUMN {col_name} {col_def};")


def rollback_migration_015(conn: sqlite3.Connection) -> bool:
    """Reverse Migration 15 cleanly."""
    applied = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 15;"
    ).fetchone()
    if applied is None:
        return False

    for col_name in (
        "receipt_key_version",
        "receipt_secret_grace_until",
        "previous_encrypted_receipt_secret",
        "encrypted_receipt_secret",
    ):
        if _column_exists(conn, "connector_accounts", col_name):
            conn.execute(f"ALTER TABLE connector_accounts DROP COLUMN {col_name};")

    conn.execute("DELETE FROM schema_migrations WHERE version = 15;")
    conn.commit()
    return True


def rollback_to_version(conn: sqlite3.Connection, target_version: int = 5) -> list[int]:
    """
    Safely roll back migrations in reverse dependency order down to `target_version`
    (preserving all user, document, conversation, and message data).
    """
    rolled_back: list[int] = []
    if target_version < 15 and rollback_migration_015(conn):
        rolled_back.append(15)
    if target_version < 14 and rollback_migration_014(conn):
        rolled_back.append(14)
    if target_version < 13 and rollback_migration_013(conn):
        rolled_back.append(13)
    if target_version < 12 and rollback_migration_012(conn):
        rolled_back.append(12)
    if target_version < 11 and rollback_migration_011(conn):
        rolled_back.append(11)
    if target_version < 10 and rollback_migration_010(conn):
        rolled_back.append(10)
    if target_version < 9 and rollback_migration_009(conn):
        rolled_back.append(9)
    if target_version < 8 and rollback_migration_008(conn):
        rolled_back.append(8)
    if target_version < 7 and rollback_migration_007(conn):
        rolled_back.append(7)
    if target_version < 6 and rollback_migration_006(conn):
        rolled_back.append(6)
    return rolled_back


MIGRATIONS = [
    (1, "baseline_conversations_messages", _migration_001_baseline),
    (2, "platform_tables_situations_docs_memory_workflows_audit", _migration_002_platform_tables),
    (3, "auth_sessions_table", _migration_003_auth_sessions),
    (4, "login_rate_limiting_table", _migration_004_login_rate_limiting),
    (5, "document_lineage_and_evidence_lifecycle", _migration_005_lineage_and_evidence_lifecycle),
    (6, "generalized_lineage_edges", _migration_006_generalized_lineage_graph),
    (7, "derived_segments_provenance", _migration_007_derived_segments),
    (8, "pending_lineage_recovery", _migration_008_pending_lineage),
    (9, "tenants_and_background_jobs", _migration_009_tenants_and_background_jobs),
    (10, "contextual_memory_and_context_graph", _migration_010_contextual_memory_and_context_graph),
    (11, "action_center_and_notifications", _migration_011_action_center_and_notifications),
    (12, "ops_reliability_correlation_and_feedback", _migration_012_ops_reliability_correlation_and_feedback),
    (13, "worker_leases_scheduler_and_connectors", _migration_013_worker_leases_scheduler_and_connectors),
    (14, "trusted_integrations_and_governed_autonomy", _migration_014_trusted_integrations_and_governed_autonomy),
    (15, "separate_inbound_receipt_secrets", _migration_015_separate_inbound_receipt_secrets),
]


def run_migrations(conn: sqlite3.Connection) -> list[int]:
    """Apply all pending migrations in order and return applied version numbers."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        );
        """
    )
    applied_rows = conn.execute("SELECT version FROM schema_migrations;").fetchall()
    applied_versions = {row[0] for row in applied_rows}

    newly_applied: list[int] = []
    for version, name, fn in MIGRATIONS:
        if version in applied_versions:
            continue
        fn(conn)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, _now_iso()),
        )
        newly_applied.append(version)

    conn.commit()
    return newly_applied
