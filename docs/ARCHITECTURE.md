# TATTVA Architecture

## Runtime Components

```text
Streamlit / Next.js
        |
        | Browser or server-side request
        v
FastAPI /api/v1/ routes
        |
        v
AppContainer + service layer
        |
  +-----+------+----------------+
  |            |                |
SQLite       Vector store    Knowledge graph
  |            |                |
Jobs/audit   FAISS/NumPy      Graph RAG metadata
```

The Next.js application is deployed on port 3000 in development. FastAPI normally runs on port 8000. Next.js server-side API routes can proxy or adapt requests to the backend without exposing secrets to the browser.

## Backend Structure

- `src/api/main.py` constructs the FastAPI application, middleware, exception handlers, security headers, and routers.
- `src/api/deps.py` builds the shared `AppContainer`, authentication dependencies, tenant context, client IP resolution, and rate limiting.
- `src/api/routes_*.py` implement HTTP endpoints for health, authentication, conversations, documents, intelligence, actions, and connectors.
- `src/services/` coordinates domain behavior while route modules remain transport-aware.
- `src/database.py` owns SQLite migrations and application persistence.

## Request and Intelligence Flow

1. A request is authenticated and mapped to a user or tenant context.
2. Query understanding identifies structured intent and relevant entity/date information.
3. Document retrieval combines semantic and hybrid search against the vector store.
4. Retrieved chunks are filtered for relevance and evidence sufficiency.
5. Evidence and temporal engines validate claims against source passages.
6. The model router executes a provider-backed response with a low-temperature prompt.
7. Citations, lineage, audit metadata, and final status are returned to the caller.
8. If evidence is insufficient, the system rejects or qualifies the answer instead of guessing.

## Data Stores

### SQLite

SQLite stores users, sessions, conversations, messages, citations, jobs, audit records, memory state, workflow state, and connector state. It is the durable system-of-record for application operations.

### Vector Store

The vector store owns embeddings and chunk metadata. `FAISSVectorStore` supports persisted cosine-similarity search while the current runtime also supports NumPy-backed behavior.

### Knowledge Graph

The knowledge graph stores extracted entities and relationships for graph-enhanced retrieval and document intelligence.

## Background Processing

`BackgroundJobManager` persists jobs in SQLite. `TattvaSchedulerWorker` claims and executes work in-process. This design gives durable job records but requires exactly one worker because scheduling and in-memory state are not distributed.

## Security Boundary

FastAPI applies TrustedHost, CORS, security headers, bearer session validation, rate limiting, and production configuration checks. Next.js owns security headers for frontend and server-side proxy responses. Browser sessions and CSRF handling must remain on the Next.js side for the BFF architecture.

## Persistence and Deployment Invariant

Deployments that hold application state must preserve the SQLite database, vectorstore, knowledge graph, and uploaded-document volumes. Backups must include all four state surfaces or a consistent point-in-time snapshot of those surfaces.

## Verified Implementation Boundaries

- `ConversationDatabase` invokes the versioned migration runner at initialization; `src/migrations.py` registers versions 1 through 15.
- The Next.js BFF stores the bearer token in an HttpOnly `tattva_session` cookie, sets a separate readable CSRF cookie, checks the CSRF header on mutations, and forwards the bearer token server-side. The backend API also supports direct bearer-token clients.
- Background job records and leases are durable in SQLite, but `TattvaSchedulerWorker` runs in a process-local thread. The rate limiter is in-memory. The application therefore enforces a one-worker deployment constraint.
- Connector key rotation and receipt-key rotation use SQLite `BEGIN IMMEDIATE` transactions and update audit records. The receipt key supports a previous-key grace window.
- `BackupManager` implements backup, verification, retention pruning, and restore primitives, but no production service, route, scheduled job, or CLI invokes it in the current source tree. The presence of primitives and a phase test is not evidence of an operational backup service.
- No Docker/Compose, infrastructure-as-code, or GitHub Actions deployment/security workflow was found in the inspected workspace. `docs/DEPLOYMENT.md` is guidance, not deployment automation.
