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

- `TATTVA_SECRET_KEY`: connector credential encryption
- `TATTVA_BACKUP_KEY`: encrypted backup and restore operations
- `GEMINI_API_KEY`: model provider access

The backup key and connector key must remain separately escrowed from backups and application volumes.

## Backup Security

`src/backup.py` provides an online SQLite snapshot, vector and knowledge graph file capture, AES-GCM encryption, and SHA-256 manifest verification. Restore requires explicit confirmation before overwriting an existing database and checks SQLite integrity afterward. These are library primitives only: no application call site or automated production backup/restore workflow was found. The archive extractor checks absolute and parent-traversal names, but restore behavior has not been independently security-tested in this handover.

Connector encryption uses AES-256-GCM with random salt/nonce and AAD context. Connector and inbound receipt rotation re-read state inside `BEGIN IMMEDIATE` transactions; receipt-secret rotation supports a grace period. The backup key derivation accepts `TATTVA_BACKUP_KEY` but also falls back to `TATTVA_SECRET_KEY`, so code does not enforce that production backup and connector keys are distinct even though deployment guidance requires separate secrets.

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
