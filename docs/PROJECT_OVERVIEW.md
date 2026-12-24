# TATTVA Project Overview

## Purpose

TATTVA is a Personal Intelligence Operating System that helps users understand public-service procedures and personal situations using retrieved, inspectable evidence. It is designed around the principles **Evidence before eloquence**, **Trust before autonomy**, and **User control before automation**.

The primary product use case is grounded question answering over official government documents, with supporting citations, page references, document lineage, and clear refusal behavior when evidence is insufficient.

## User-Facing Interfaces

- **Streamlit UI:** `app.py` provides the original chat experience, document upload, citations, conversation history, and integrated intelligence features.
- **Next.js UI:** `frontend/` provides the production-oriented web application at port 3000, including situation, knowledge, memory, operations, workflow, action, and settings views.
- **FastAPI:** `src/api/main.py` exposes shared `/api/v1/` endpoints for both interfaces and automation clients.

## Core Capabilities

- PDF ingestion, text extraction, chunking, embeddings, and FAISS retrieval
- Hybrid retrieval, relevance gating, claim-level evidence validation, and temporal reasoning
- Page-level citations and multi-source document lineage
- Situation classification and structured query understanding
- Knowledge graph construction and graph-assisted retrieval
- Governed personal memory with permission-aware access
- Action recommendations and durable background jobs
- External connectors with SSRF protection and webhook verification
- Role-aware authentication, server-side sessions, audit controls, and encrypted backups
- Multilingual and cross-language retrieval support

## Technology

- Python 3.11+ and FastAPI
- SQLite for users, conversations, sessions, jobs, audit-related state, and application records
- FAISS or NumPy-based vector storage, Sentence Transformers or Gemini embeddings
- Gemini or provider-routed LLM execution
- Next.js 15, React 19, Tailwind CSS, TanStack Query
- Streamlit for the local application UI
- Vitest and Playwright for frontend testing
- pytest-style scripts and focused integration tests for backend and phase validation

## Repository Map

- `app.py`: Streamlit application entrypoint
- `src/api/`: FastAPI application, routes, dependencies, and schemas
- `src/services/`: Shared application service layer
- `src/`: Domain engines, retrieval, persistence, security, and integrations
- `frontend/`: Next.js web application
- `scripts/`: Ingestion, benchmark, evaluation, and phase verification scripts
- `database/`: SQLite runtime data
- `vectorstore/`: Persisted vector and knowledge metadata
- `data/`: Official and uploaded source documents
- `docs/`: Architecture, deployment, API, and project documentation

## Current Data and Runtime Model

TATTVA uses local state by default. SQLite stores durable application records and FAISS/NumPy files store vector state. The service container owns shared database, embeddings, vector, knowledge graph, jobs, services, and scheduler instances.

The scheduler and rate limiters are process-local. Therefore, production must run exactly one FastAPI worker until distributed implementations replace those in-memory components.

## Handover Verification Snapshot

Assessment date: 2026-12-24. This snapshot reflects the current workspace, not historical phase claims.

- Implemented in code: FastAPI route/service layering, SQLite migrations 1-15, session authentication, user/tenant scoping, RAG and knowledge graph, action approvals, controlled autonomy, connector/webhook protections, durable SQLite jobs, and the in-process scheduler.
- Operationally limited: scheduler and rate limits remain process-local; the API rejects multiple workers unless the unsafe override is set.
- Partially present but not operationalized: `src/backup.py` and `scripts/test_phase14_production.py` exist, but the backup manager has no application or scheduler call site. Scheduled/off-host backups and production restore drills are not demonstrated.
- Historical Phase 13 was a discovery-only audit per the project handover. Phase 14 remains pending and unauthorized. The Phase 14-labeled source and tests already in this workspace conflict with the premise that no Phase 14 code exists; do not extend them without authorization.
- Dependency status: `requirements.txt` includes `cryptography`; a 108-pin `requirements.lock` and frontend `package-lock.json` exist. The Python lock uses UTF-16 encoding and is not shown to be consumed by CI. Current `npm audit` reports 10 vulnerabilities (3 critical, 3 high, 4 moderate).
- Verification run: frontend Vitest passed 5 tests and `npm run typecheck` passed. Backend tests did not run: the local pytest launcher points to an obsolete path and the available system Python has no pytest.
- The root README still presents a Streamlit-only early RAG layout and should not be treated as the authoritative architecture description.

The workspace `.env.example` contains a credential-shaped provider-key value rather than a placeholder; its value is intentionally not repeated here. The file was not listed by `git ls-files` during this assessment. Replace it before any commit and revoke the key if it is genuine.
