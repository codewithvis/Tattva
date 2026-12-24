# TATTVA API Reference (`/api/v1/`)

**Product:** TATTVA — Personal Intelligence Operating System  
**Tagline:** *Understand Everything That Matters.*  
**OpenAPI Spec:** [openapi.json](./openapi.json)  
**Interactive Docs (when running locally):** `/api/v1/docs` and `/api/v1/redoc`

## Running the API Server

```powershell
.\venv\Scripts\python.exe -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

## Authentication & Session Model

- All private endpoints require `Authorization: Bearer <token>`.
- `POST /api/v1/auth/login` returns a server-side SHA-256 session token (`expires_in_hours=12`).
- `POST /api/v1/auth/refresh` performs safe **session token rotation** (validates the active Bearer token, issues a new session token, and revokes the previous token) because TATTVA does not use separate long-lived refresh tokens.
- `POST /api/v1/auth/change-password` updates the password hash and revokes all active sessions.
- `user_id` and `tenant_id` are derived exclusively from the validated server-side session, never from client request parameters.

## Endpoint Groups

- **Health & Operations**:
  - Public: `GET /api/v1/health`, `GET /api/v1/ready`
  - Admin-only: `GET /api/v1/admin/diagnostics` (requires `role=admin`)
- **Auth**: `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `POST /api/v1/auth/logout`, `POST /api/v1/auth/refresh`, `POST /api/v1/auth/change-password`, `GET /api/v1/auth/me`
- **Conversations**: `POST /api/v1/conversations`, `GET /api/v1/conversations`, `GET /api/v1/conversations/{conv_id}`, `DELETE /api/v1/conversations/{conv_id}`
- **Documents & Jobs**: `POST /api/v1/documents/upload`, `GET /api/v1/documents`, `GET /api/v1/documents/{doc_id}`, `GET /api/v1/documents/{doc_id}/analysis`, `DELETE /api/v1/documents/{doc_id}?mode=standard|privacy`, `GET /api/v1/documents/jobs`, `GET /api/v1/documents/jobs/{job_id}`
- **Action Center & Notifications**: `GET /api/v1/actions/registry`, `GET /api/v1/actions/recommendations`, `POST/GET /api/v1/actions`, `GET /api/v1/actions/{action_id}`, `PATCH /api/v1/actions/{action_id}/parameters`, `POST /api/v1/actions/{action_id}/approval`, `POST /api/v1/actions/{action_id}/execute`, `GET /api/v1/notifications`, `POST /api/v1/notifications/check`, `POST /api/v1/notifications/{notif_id}/read|dismiss|snooze`, `GET/PUT /api/v1/notifications/preferences`
