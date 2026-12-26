# TATTVA Production Roadmap

## Immediate Priorities

- Treat Phase 14 as pending and unauthorized. The workspace already contains Phase 14-labeled backup code and tests; first reconcile ownership, provenance, and permitted scope before changing those artifacts.
- Replace the credential-shaped value in the local `.env.example` with a non-secret placeholder before it is committed, and revoke it if it is genuine.
- Phase 14B/14C dependency remediation and test/CI reproducibility are implemented; the other Phase 14 work remains pending authorization.
- The frontend audit is clean after upgrading Vitest/Vite/jsdom and overriding Next.js 15's nested PostCSS dependency. Re-run both npm audit commands on every dependency change.
- A clean Python 3.13 venv installed all 108 pins from `requirements.lock`, passed `pip check`, and ran the backend suite. The lock parses despite UTF-16 encoding; the exact install command is `python -m pip install -r requirements.lock`.
- `pip-audit -r requirements.lock` still reports Pillow 13.0.0 (`CVE-2026-137940`, Moderate; no fixed version listed). TATTVA code accepts PDF uploads and contains no Pillow/ImageMath use, so the reported crafted-TIFF/ImageMath crash is not reachable through the inspected application paths. Do not suppress the audit; track the upstream patch and reassess.
- Add deployment-only enforcement in Phase 14G: when `TATTVA_ENV=production`, reject `TATTVA_ALLOW_UNSAFE_MULTI_WORKER=true` and unconditionally fail startup if either worker-count variable exceeds one. This change is not part of 14B/14C.
- Align `README.md` with the actual FastAPI/Next.js/Streamlit architecture and link the verified architecture and security docs.
- Keep API, deployment, security, and OpenAPI documentation synchronized with implementation.

## Reliability

- Preserve the single-worker operating constraint and document it in deployment checks. Any distributed queue or shared rate-limiter proposal, including Redis or Celery, requires explicit user authorization; do not introduce either as routine production hardening.
- Integrate backup creation, retention, off-host replication, monitoring, and restore drills only after Phase 14 is authorized. The current backup manager is not invoked by application code.
- Add distributed tracing and structured service metrics.
- Add health checks for database, vector store, knowledge graph, model provider, and background worker readiness.
- Introduce controlled retry policies for document ingestion and external connectors.

## Security

- Rotate and audit connector and backup secrets independently.
- Add centralized audit export and immutable retention controls.
- Add stronger organization and tenant authorization policies.
- Continue source and schema validation for all connectors and uploads.
- Expand security regression tests for SSRF, CSRF, session, CORS, and header behavior.
- Add periodic dependency and container vulnerability scanning.

## Verified Blockers and Phase 14 Order

The following are repository findings, not claims that the implementation has passed production acceptance:

- The frontend security headers exist, `cryptography` is declared, and connector key rotations are transaction-protected; those Phase 13 findings appear addressed in code.
- Frontend `npm audit` and `npm audit --omit=dev` both report zero findings. Resolved versions include Next.js 15.5.31, nested PostCSS 8.5.35, Vitest 4.1.12, Vite 6.4.6, jsdom 28.1.0, and parse5 8.1.1; no Next.js 16 migration was needed.
- The repository pytest bootstrap now selects hashing embeddings and NumPy only for test processes, avoiding import-time dependence on the persisted vectorstore while leaving production defaults unchanged. Full backend tests: 64 passed, 3 live Gemini tests skipped by an explicit opt-in gate.
- Frontend verification: isolated `npm ci` succeeded; Vitest 5/5, TypeScript typecheck, lint, production build, and Playwright 1/1 passed. `next lint` emits a deprecation notice but remains functional on Next.js 15.
- The Python dependency audit still has one Moderate Pillow finding. CI intentionally runs the audit without suppressing it and will remain failing at that gate until upstream publishes a fix or the dependency is removed/updated safely.
- A Python 3.14 tar extraction deprecation warning remains in the existing backup restore code; modifying that Phase 14 artifact is outside 14B/14C.
- `src/backup.py` is only called by its test module. Tests exercise real SQLite backup, AES-GCM verify/tamper handling, and restore, but use synthetic FAISS bytes and a simple graph JSON; they do not reload either store, assert retention pruning, or test concurrent writes. The backup manager copies only top-level vectorstore files, takes no vector/graph snapshot locks, omits source/uploaded documents, and is not atomic across database/index/graph restore.
- Phase 14D now writes version-2 AES-256-GCM backups with key ID/version and integrity metadata. Production backup creation requires a dedicated `TATTVA_BACKUP_KEY`, rejects equality with configured connector keys and retained versions, and never falls back to `TATTVA_SECRET_KEY`. Legacy v1 restores require explicit key/source selection; key rotation retains old keys through `TATTVA_BACKUP_KEY_V<n>` without rewriting old bundles.
- Automated backup scheduling, off-host replication, production restore drills, deployment automation, and external penetration testing remain unverified or absent. Existing `BackupManager` retention is local-file pruning only and is not invoked by application lifecycle code.

Recommended order, contingent on explicit Phase 14 authorization:

1. Confirm the phase scope and disposition of the already-present backup module and tests.
2. Monitor and remediate the Pillow advisory when an upstream fix becomes available, or reassess whether the transitive dependency can be safely removed.
3. Keep the clean backend/frontend test and audit jobs required in CI; address any future dependency findings before release.
4. Enforce distinct production connector and backup keys, define backup key version/recovery policy, and review archive validation and restore atomicity.
5. Add a coordinated snapshot barrier for SQLite plus vector and graph state; include required source documents or explicitly define their separate recovery source.
6. Integrate opt-in scheduled backup into the existing single-worker lifecycle, with local retention, off-host encrypted replication, alerting, and disposable restore drills.
7. In Phase 14G, harden the production multi-worker override as specified above; complete deployment/runbook validation and obtain an independent penetration test before production sign-off.

Do not change the one-worker model or add distributed infrastructure within this order without separate authorization.

## Evidence Quality

- Track citation precision and unsupported-answer rates in evaluation datasets.
- Expand temporal and cross-document conflict detection.
- Improve document freshness and source provenance metadata.
- Add formal claim review workflows for high-risk procedures.
- Calibrate relevance thresholds against multilingual and domain-specific benchmarks.

## Scalability

- Separate ingestion workers from query-serving resources.
- Add incremental index updates and index versioning.
- Introduce distributed object storage for source documents and backups.
- Evaluate database migration options before SQLite reaches deployment-scale limits.
- Add regional and provider routing controls for model execution.

## Operations

- Define deployment canaries and rollback criteria.
- Add synthetic checks for authentication, retrieval, citations, and document uploads.
- Alert on worker lag, failed jobs, ingestion failures, provider errors, and evidence refusal spikes.
- Define ownership and response procedures for audit, privacy, and backup incidents.

## Exit Criteria

A production rollout should require:

- One healthy application worker with a durable state volume
- Valid production hosts, origins, proxy settings, and HTTPS configuration
- Separate secret escrow and tested backup restoration
- Passing backend, frontend, security, and API contract checks
- Verified citations and explicit unsupported-answer behavior
- Monitoring and rollback procedures available before traffic is enabled
