# TATTVA Production Roadmap

## Immediate Priorities

- Treat Phase 14 as pending and unauthorized. The workspace already contains Phase 14-labeled backup code and tests; first reconcile ownership, provenance, and permitted scope before changing those artifacts.
- Replace the credential-shaped value in the local `.env.example` with a non-secret placeholder before it is committed, and revoke it if it is genuine.
- Establish a reproducible Python environment and verify that the Python lock is consumable by the chosen installer. Add a dependency vulnerability audit to the approved CI/release process; no such workflow was found.
- Upgrade/remediate current frontend advisories. As of 2026-12-24, `npm audit` reports 10 findings: 3 critical, 3 high, and 4 moderate.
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
- The frontend dependency audit remains open (10 findings, including 3 critical). A Python lock exists (108 exact pins) but has UTF-16 encoding; its installer compatibility and vulnerability status were not verified.
- Backend tests were not executable in this environment: the workspace virtualenv launchers reference an obsolete project path, and system Python has no pytest. Frontend tests and typecheck did run successfully.
- Automated backup scheduling, off-host replication, production restore drills, deployment automation, and external penetration testing remain unverified or absent.

Recommended order, contingent on explicit Phase 14 authorization:

1. Confirm the phase scope and disposition of the already-present backup module and tests.
2. Restore a reproducible backend test environment; run security, migration, connector, and backup regression suites.
3. Remediate npm advisories and establish auditable Python lockfile and dependency-scan workflows.
4. Enforce distinct production connector and backup keys, and review backup archive validation and restore atomicity.
5. Integrate scheduled backups, retention, off-host encrypted storage, alerting, and disposable restore drills.
6. Complete deployment/runbook validation and obtain an independent penetration test before production sign-off.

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
