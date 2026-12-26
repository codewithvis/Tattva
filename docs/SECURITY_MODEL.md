# TATTVA Security Model

## Security Principles

TATTVA treats evidence, identity, autonomy, and external integration as security-sensitive boundaries. The system fails closed for unsafe configuration and does not guess when evidence is insufficient.

## Authentication

- Passwords use PBKDF2-HMAC-SHA256 with a random salt and 600,000 iterations.
- Unknown usernames receive a dummy verification cost to reduce enumeration timing differences.
- Login attempts are limited and temporarily locked after repeated failures.
- Sessions are stored as token hashes, not raw bearer tokens.
- Sessions expire and are revoked on logout or password change.
- Protected API endpoints require bearer authentication and tenant/user context.

## Authorization

The application distinguishes citizen and administrator roles where role-specific operations are present. Route handlers and services must validate access at the operation boundary. Memory, conversations, actions, connectors, and sensitive data must remain scoped to the owning user or authorized tenant.

## Request Protection

- TrustedHost middleware prevents unconfigured hostnames in production.
- CORS is explicit and credentials-bearing origins are allowlisted.
- Direct FastAPI responses receive security headers.
- Next.js owns headers for frontend HTML, static assets, SSR, and BFF responses.
- Request IDs support correlation across logs and error responses.
- Login and general API traffic have process-local sliding-window rate limits.
- Production rejects wildcard hosts and unsafe multi-worker process settings.

## Upload and Document Safety

Uploads are limited to allowed PDF types and configured size limits. File names, paths, metadata, duplicate handling, and storage locations must be validated before ingestion. Personal and official documents remain distinguishable in source metadata and citations.

## External Connectors

- Outbound destinations require strict URL validation and redirect policy enforcement.
- DNS rebinding and private-address access are blocked by the SSRF protections.
- Webhook receipts use verification secrets and receipt deduplication.
- Connector credentials are encrypted through the connector secret key.
- Connector operations must emit auditable results and preserve least privilege.

## Data Privacy and Retention

Personal memory, document lineage, and uploaded sources require explicit permission boundaries. Deletes and privacy operations must propagate to derived indexes and graph data where applicable. Audit records must use sanitized detail fields and must not contain credentials or secret material.

## Secrets

Required production secrets include:

- `TATTVA_SECRET_KEY`: connector credential encryption fallback only
- `TATTVA_BACKUP_KEY`: dedicated current backup encryption key; new production backups fail if it is absent
- `TATTVA_BACKUP_KEY_VERSION`: positive integer identifying the current key generation (defaults to `1`)
- `TATTVA_BACKUP_KEY_ID`: non-secret key identifier recorded in new manifests (defaults to `backup-v<version>`)
- `TATTVA_BACKUP_KEY_V<n>`: retained key material for restoring v2 backups encrypted under older versions
- `GEMINI_API_KEY`: model provider access

Backup keys and connector keys must be independently generated and separately escrowed from backups and application volumes. Runtime configuration rejects a backup key equal to `TATTVA_SECRET_KEY`, any `TATTVA_CONNECTOR_KEY_V<n>`, or a retained backup key from a different version. New production writes require `TATTVA_BACKUP_KEY` and disallow per-call key overrides; they never fall back to connector keys. Development/test may use the dedicated non-production backup fallback; production may not.

## Backup Security

New backups use format v2: an AES-256-GCM authenticated envelope with a magic/version prefix and AAD bound to the bundle name, key identifier, key version, algorithm, and creation timestamp. The manifest records format version, algorithm, key ID/version, creation time, ciphertext/archive SHA-256 hashes, and size; it never records key material. Unsupported formats fail closed. Key material must be at least 32 characters with basic character diversity.

Legacy v1 backups have no key identifier or algorithm metadata. They are recognized as legacy and are never decrypted by guessing among current secrets. Restore requires `TATTVA_LEGACY_BACKUP_KEY` or an explicit `TATTVA_LEGACY_BACKUP_KEY_SOURCE` of `backup`, `connector`, or development/test-only `development`. The `connector` source reads `TATTVA_SECRET_KEY` only for that explicit legacy restore path. Missing-key and wrong-key errors do not disclose key values, and decrypt/format/database-integrity failures occur before restore writes.

Restore requires explicit confirmation before replacing any existing database, vector-store, or graph target. Target data is staged before promotion; if a promotion step fails, the restore code removes newly promoted paths and restores the previous targets. A process or machine failure during the multi-path promotion is not a single crash-atomic transaction and must be covered by restore drills.

Rotation is configuration-based and does not rewrite old bundles: point `TATTVA_BACKUP_KEY` at newly generated material, increment `TATTVA_BACKUP_KEY_VERSION`, and set a new `TATTVA_BACKUP_KEY_ID`. Retain every prior key as `TATTVA_BACKUP_KEY_V<old-version>` in the secrets manager for as long as backups of that version must remain recoverable. No old keys are deleted automatically. Losing a key makes backups encrypted by that key version unrecoverable.

`src/backup.py` remains a library primitive only: no application call site or automated production backup/restore workflow was found. Scheduling, off-host replication, and restore drills remain outside Phase 14D.

Connector encryption remains unchanged: AES-256-GCM with random salt/nonce and owner/connector AAD, using `TATTVA_CONNECTOR_KEY_V<n>` or the existing `TATTVA_SECRET_KEY` fallback. Connector and inbound receipt rotation continue to use their existing connector key versions and receipt grace period; backup key versions are a separate namespace.

## Single-Worker Constraint

The scheduler and several rate limiters are process-local. TATTVA runs exactly one FastAPI worker until distributed implementations are introduced. Multi-worker startup is blocked unless an explicit unsafe override is configured.

## Handover Findings

- FastAPI validates production allowed hosts, configures explicit CORS, adds security headers and request IDs, disables API docs by default in production, and rejects multi-worker configuration by default.
- Next.js applies security headers in `frontend/next.config.ts`. Its BFF uses HttpOnly session cookies, a separate CSRF token, constant-time token comparison, path normalization, and server-side backend requests.
- `cryptography` is listed in `requirements.txt` and pinned in the local Python lock. The frontend lock currently has 10 npm audit findings (3 critical, 3 high, 4 moderate); direct affected packages include Next.js, Vitest, and jsdom.
- The local `.env.example` contains a credential-shaped API-key value rather than a placeholder. It was not listed by `git ls-files` during this assessment; do not commit it, replace it with a placeholder, and rotate the credential if genuine.
- No external penetration-test evidence was found. The Phase 13 report's claim that testing was not performed therefore remains unverified and should be treated as an outstanding production gate.

## Threat Priorities

1. Secret and session disclosure
2. Unauthenticated or cross-tenant data access
3. SSRF and malicious connector destinations
4. Prompt or source material manipulation
5. Ungrounded generated claims
6. Unsafe backup restore or key reuse
