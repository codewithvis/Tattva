# TATTVA Repository Instructions

## Project Identity

TATTVA is an evidence-grounded Personal Intelligence Operating System. Prefer transparent, auditable behavior over speculative intelligence.

Core principles:
- Evidence before eloquence
- Trust before autonomy
- User control before automation
- Citation and lineage are product requirements, not optional metadata

## Architecture

- FastAPI backend lives in `src/api/` and uses the `/api/v1/` prefix.
- The shared application state and services live in `src/api/deps.py` and `src/services/`.
- Persistence is SQLite through `src/database.py`.
- Vector search uses the store in `src/vector_store.py`; knowledge graph state is separate in `src/knowledge_graph.py`.
- The Next.js application is in `frontend/` and communicates with FastAPI through server-side BFF routes under `frontend/src/app/api/` when browser security requires it.
- The Streamlit application remains a supported UI entrypoint through `app.py`.
- Background work uses `src/jobs.py` and `src/worker.py`. The scheduler is process-local and requires exactly one worker.

## Development Rules

- Preserve the existing module ownership: API route logic in route modules, domain orchestration in `src/`, shared persistence in `src/database.py`, and UI code in `frontend/` or `app.py`.
- Preserve the modular-monolith architecture. Do not introduce microservices.
- Do not introduce Redis or Celery without explicit user authorization; retain and document the current single-process constraints in the meantime.
- Preserve existing API contracts unless a change is approved. Maintain backward compatibility wherever practical.
- Keep the FastAPI and Next.js boundaries explicit. Do not expose model keys or secrets to browser code.
- Never bypass citation, relevance, lineage, permission, or audit checks to make an answer more convenient.
- Preserve tenant/user scoping and session validation on all protected operations.
- Do not silently fabricate missing evidence or rules. Unsupported answers should remain explicitly unsupported.
- Use database migrations for schema changes. Never mutate deployed schema without a migration.
- Never weaken security controls to make tests pass. Add regression tests for security-sensitive changes.
- Keep settings in `config.py` or environment variables. Do not hardcode secrets, hosts, origins, API keys, or deployment-specific values.
- Prefer focused changes and existing abstractions. Avoid broad rewrites unless the user explicitly requests one.

## Security Constraints

- In production, `TATTVA_ALLOWED_HOSTS` must be explicit and `TATTVA_CORS_ORIGINS` must contain only approved HTTPS origins.
- Use one FastAPI worker. Do not add distributed assumptions around the in-process scheduler or rate limiter.
- FastAPI and Next.js own security headers for their respective response surfaces; reverse proxies must not duplicate CSP or frame headers.
- Connector and backup secrets must use separate environment keys: `TATTVA_SECRET_KEY` and `TATTVA_BACKUP_KEY`.
- Validate uploads, URLs, redirects, MIME types, and connector destinations. Preserve SSRF and privacy protections.
- Use parameterized SQL and existing database access patterns. Never log, commit, or expose credentials, raw session tokens, secret material, or personal data.

## Testing

Before completion:
- Run focused backend tests for the changed module, then the relevant phase test in `scripts/` when available.
- Run `cd frontend && npm run typecheck` for TypeScript changes.
- Run `cd frontend && npm test -- --run` or targeted Vitest tests for frontend behavior.
- Run `cd frontend && npm run test:e2e` only for workflow changes that affect browser interactions.
- Report unrun tests and environment blockers explicitly. Never claim a test passed unless it was actually executed.

## Documentation

- Update `docs/` when behavior, APIs, security requirements, deployment constraints, or project phases change.
- Keep OpenAPI material in `docs/api/openapi.json` synchronized with the FastAPI implementation.
- Keep deployment examples aligned with `docs/DEPLOYMENT.md` and the production settings in `src/api/main.py`.
