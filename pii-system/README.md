# PII

PII is a FastAPI-based PII de-identification prototype with a static HTML/CSS/JavaScript frontend and optional local Ollama integration.

## Features

- Import CSV, TXT, JSON, XLS, and XLSX datasets
- Detect and replace common Taiwanese PII with format-preserving mock data
- Export de-identified datasets and value mappings
- Tune generated samples through an Ollama-compatible chat API
- Central IAM login through Authorization Code + PKCE
- Independent PII roles and revocable local sessions
- Separate user workspace and administrator console
- Administrator account/role management and persistent audit records

## Setup

資料庫已改為 PostgreSQL（見 `database/migrations/0001_init.sql` 的 `pii` schema），不再使用 SQLite。啟動前先確認：

1. `enterprise-ai-platform` 根目錄 `.env` 已設定三組不同的資料庫密碼；只從根目錄執行 `sudo docker compose up -d`，會一次啟動所有系統、等待 PostgreSQL 並套用 migration。
2. `.env`（複製自 `.env.example`）裡的 `DATABASE_URL` 指向正確的帳號密碼，例如：
   ```
   DATABASE_URL=postgresql://pii_svc:<密碼>@127.0.0.1:5432/platform
   ```

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

3. Central IAM is the sibling `central-iam/` service on port 8000. Root Compose
   starts it automatically and uses `IAM_INTERNAL_URL` for container-to-container calls.
4. Start with `uvicorn backend.main:app --host 127.0.0.1 --port 8002`.
5. Open `http://127.0.0.1:8002`.

## Authentication and roles

- Users can upload, process, tune, and export de-identified data.
- Administrators open on a separate console and can manage accounts, roles,
  account status, password resets, Ollama settings, and audit records.
- PII never reads the central IAM database directly. Its own roles and
  sessions are stored in PostgreSQL's `pii` schema (`pii.app_users`,
  `pii.app_sessions`).
- Set `SECURE_COOKIE=true` when the service is behind HTTPS.

## Security status

This repository remains a prototype and requires deployment hardening before
production use. Processed datasets are currently kept in application memory and
upload size limits are not yet enforced.
