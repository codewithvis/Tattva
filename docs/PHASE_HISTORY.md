# TATTVA Phase History

This document summarizes the implementation milestones reflected in the repository. Exact phase boundaries overlap in several modules, so the list describes capability groups rather than isolated releases.

## Foundation and Retrieval

- Core PDF loading, cleaning, chunking, embeddings, vector storage, and relevance-gated retrieval
- Citation support and claim-level source validation
- SQLite conversation and document metadata persistence
- Hybrid retrieval, multilingual search, and structured query understanding

## Intelligence and Knowledge

- Document intelligence, semantic date classification, and source lineage
- Knowledge graph construction and graph retrieval
- Evidence sufficiency and temporal reasoning
- Situation classification and proactive monitoring

## Shared Application Platform

- FastAPI `/api/v1/` application and shared service container
- Authentication, sessions, tenant context, role checks, and conversation services
- Shared document and intelligence APIs for Streamlit and Next.js
- Durable background jobs and process-local scheduler

## Actions and Operations

- Action engine and action center
- Permissioned memory and personal context graphs
- Workflow engine and scheduled recommendations
- Notifications and operational event handling

## Connectors and Verification

- Modular connector interfaces
- Strict outbound URL and DNS rebinding protection
- Signed webhook receipts and inbound verification
- Connector verification and trust state
- Trust, autonomy, and governance controls

## Security and Hardening

- Password hashing and login lockout
- Server-side session validation and password-change revocation
- CORS, TrustedHost, CSP, and reverse-proxy safeguards
- Rate limiting and request correlation
- Audit detail sanitization and security test coverage
- Dual-key backup design, online SQLite snapshot, encrypted archive, and manifest verification

## Production Readiness

- Explicit production host and origin configuration
- One-worker startup guard
- Disabled API documentation by default in production
- Next.js and FastAPI security header ownership
- Encrypted backup and restore workflows
- Deployment, health, API, and evaluation documentation

## Verification

Phase scripts in `scripts/` cover security, operations, trust, memory, actions, connectors, and production behavior. Backend and frontend test suites should be kept aligned with the phase capabilities they verify.

## Handover Status (2026-12-24)

The project handover states that Phases 1-13 are complete and Phase 13 was a discovery-only production-readiness audit. Historical completion dates and gate results were not independently available in this workspace, so this section records current repository evidence rather than asserting that every historical exit criterion passed.

Phase 14 remains pending and is not authorized for implementation. However, the current tree already contains `src/backup.py` (identified in its module docstring as Phase 14) and `scripts/test_phase14_production.py`, with backup/restore, key-rotation race, and single-worker tests. No other source module calls `BackupManager`; automated production scheduling, off-host replication, and restore-drill operations are not implemented or evidenced. The Phase 14 artifacts are documented as an existing discrepancy, not as authorization to extend or complete the phase.
