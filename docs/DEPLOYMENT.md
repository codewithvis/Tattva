# TATTVA Deployment & Disaster Recovery Guide

## 1. Single-Worker Architecture Constraint
TATTVA runs an in-process `TattvaSchedulerWorker` and in-memory `InMemorySlidingWindowRateLimiter` (`src/api/deps.py`).
- **Required:** Run FastAPI with **exactly 1 worker** (`uvicorn src.api.main:app --host 127.0.0.1 --port 8000 --workers 1`).
- Startup fails closed if `WEB_CONCURRENCY > 1` or `UVICORN_WORKERS > 1`.

## 2. Required Production Environment Variables
- `TATTVA_ENV=production`
- `TATTVA_SECRET_KEY=<32+ random characters>` (connector secret encryption)
- `TATTVA_BACKUP_KEY=<at least 32 cryptographically random characters>` (dedicated current backup key; never reuse connector key material)
- `TATTVA_BACKUP_KEY_VERSION=1` (positive integer; increment when rotating the current key)
- `TATTVA_BACKUP_KEY_ID=backup-v1` (optional non-secret label; defaults to `backup-v<version>`)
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
- New production backup creation requires `TATTVA_BACKUP_KEY`; there is no fallback to `TATTVA_SECRET_KEY`. Use independently generated keys, and keep both connector and backup keys out of backup storage.
- Format-v2 manifests include `format_version`, `encryption_algorithm`, `key_id`, `key_version`, `created_at`, and integrity hashes/size. They do not contain key material.
- Store current and historical backup keys in a secrets manager separate from the backup volume. After rotation, retain the old key as `TATTVA_BACKUP_KEY_V<old-version>`; set a new current key, increment `TATTVA_BACKUP_KEY_VERSION`, and update `TATTVA_BACKUP_KEY_ID`. Do not delete old keys until all backups requiring them have expired and recovery has been verified.
- For legacy v1 bundles (manifest `version: 1` without `format_version`), identify the original key source before restoring. Prefer setting `TATTVA_LEGACY_BACKUP_KEY` to the historical key. `TATTVA_LEGACY_BACKUP_KEY_SOURCE=backup` reads `TATTVA_BACKUP_KEY`; `connector` reads `TATTVA_SECRET_KEY`. Use either selector only if that variable still contains the original key; after rotation, provide the old key directly as `TATTVA_LEGACY_BACKUP_KEY`. `development` is accepted only in development/test. The restore path does not guess or silently use connector keys.
- If the required historical key is unavailable, restore fails before writing to targets. Existing database, vector, or graph targets require `confirm_overwrite=True`; restore stages and validates content before promotion and rolls back previous targets if a promotion step fails. A sudden process/machine failure across these multiple paths is not crash-atomic and is a required restore-drill case. Key loss makes backups encrypted with that key unrecoverable; no key recovery or automatic re-encryption is provided.
- Replicate encrypted `.tar.gz.enc` + `.manifest.json` artifacts to off-host object storage and escrow key versions separately. Run restore drills into disposable directories (`restore_backup(..., confirm_overwrite=False)` for new targets). These operations are not automated by the current application lifecycle.

### Verified Local Storage Layout

- SQLite state is at `SQLITE_DB_PATH` (default `database/lifeguard.db`); `ConversationDatabase` enables WAL, uses a 5-second busy timeout, and applies schema migrations on initialization.
- Vector state is under `VECTORSTORE_DIR` (default `vectorstore/`): FAISS `index.faiss` or NumPy `vectors.npy`, `metadata.json`, and `index_info.json`. `KnowledgeGraphStore` persists `knowledge_graph.json` in that same directory.
- User PDF files are under `UPLOADED_DOCS_DIR/<owner_id>/`; API uploads use UUID filenames and the SQLite `documents` row records `owner_id` plus `file_name`. The Streamlit path stores a sanitized client filename under the user directory.
- Official source PDFs and optional `metadata.json` are under `GOVERNMENT_DOCS_DIR`. `PROCESSED_DATA_DIR` is configurable and may contain derived artifacts. These directories are not in SQLite and are currently absent from the backup manager's constructor inputs.
- Vector and graph stores have separate interprocess file locks and atomic per-store writes, but those locks do not coordinate the database, both stores, and source-file operations as one snapshot. Document upload/deletion is not presently wrapped in a shared storage transaction.

A recovery bundle must capture the DB, both complete store formats, source documents referenced by the database, official source inputs needed for re-ingestion, and any explicitly supported processed artifacts. If a configured path is outside the bundle root or cannot be captured consistently, backup creation must fail or record an explicit recovery dependency; it must not silently omit the data.
