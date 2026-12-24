# TATTVA Deployment & Disaster Recovery Guide

## 1. Single-Worker Architecture Constraint
TATTVA runs an in-process `TattvaSchedulerWorker` and in-memory `InMemorySlidingWindowRateLimiter` (`src/api/deps.py`).
- **Required:** Run FastAPI with **exactly 1 worker** (`uvicorn src.api.main:app --host 127.0.0.1 --port 8000 --workers 1`).
- Startup fails closed if `WEB_CONCURRENCY > 1` or `UVICORN_WORKERS > 1`.

## 2. Required Production Environment Variables
- `TATTVA_ENV=production`
- `TATTVA_SECRET_KEY=<32+ random characters>` (connector secret encryption)
- `TATTVA_BACKUP_KEY=<32+ random characters>` (separate key for encrypted backups)
- `TATTVA_ALLOWED_HOSTS=<comma-separated explicit hostnames, no '*'>`
- `TATTVA_CORS_ORIGINS=<explicit https:// frontend origin(s)>`
- `TATTVA_TRUSTED_PROXIES=<reverse proxy IP/CIDR>`
- `TATTVA_BEHIND_HTTPS=true` (enables HSTS on FastAPI & Next.js)
- `TATTVA_ENABLE_DOCS=false` (default in production)
- `TATTVA_API_URL=http://127.0.0.1:8000` (Next.js server-only env var)
- `NODE_ENV=production` (enables `Secure` flag on `tattva_session` and `tattva_csrf` cookies)
- `GEMINI_API_KEY=<valid Gemini API key>`

## 3. Security Header Ownership
- **Next.js (`frontend/next.config.ts`):** Owns `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Content-Security-Policy`, and conditional `Strict-Transport-Security` for all frontend HTML, SSR, static, and `/api/*` BFF responses.
- **FastAPI (`src/api/main.py`):** Owns the same security headers for direct `/api/v1/*` backend responses (including `HTTPException` and `500` error responses).
- **Reverse Proxy:** Must terminate TLS, pass `X-Forwarded-For`, and **must not duplicate** `X-Frame-Options` or `Content-Security-Policy` headers already emitted by Next.js/FastAPI.

## 4. Backup, Off-Host Storage & Key Escrow
- Use `src.backup.BackupManager` (`sqlite3.Connection.backup()` online API + FAISS/KG snapshot + AES-256-GCM encryption + SHA-256 manifest).
- **Never** store `TATTVA_BACKUP_KEY` or `TATTVA_SECRET_KEY` on the same volume/bucket as encrypted backups.
- Replicate encrypted `.tar.gz.enc` + `.manifest.json` artifacts to off-host object storage and escrow `TATTVA_BACKUP_KEY` in a separate secrets manager.
- Run periodic restore drills into a disposable directory (`restore_backup(..., confirm_overwrite=False)` for new targets).
