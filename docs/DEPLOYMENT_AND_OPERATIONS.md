# PrepAI — Production Deployment & Operations Guide

## 1. Selected Initial Deployment Architecture

- **Frontend:** React 18 + Vite static production bundle (`npm run build --prefix frontend` -> `frontend/dist/`) served over HTTPS (CDN/static host), communicating with the backend API via `VITE_API_URL`.
- **Backend API & WebSockets:** Python 3.11 Flask application started with Gunicorn (`backend/Dockerfile`: `CMD ["gunicorn", "-c", "gunicorn.conf.py", "main:app"]`).
- **Concurrency & Rate-Limit Model:** Single Gunicorn worker (`GUNICORN_WORKERS=1`, `worker_class="gthread"`, `GUNICORN_THREADS=8`, `RATE_LIMIT_BACKEND=memory`).
  - Keeping `workers=1` ensures process-local token-bucket rate limiters (`auth_rate_limit`, `rate_limit`), password-reset `jti` replay cache (`used_reset_jti`), and response caches are atomic across all threads and concurrent `flask-sock` WebSocket streams without requiring Redis.
  - Both `backend/gunicorn.conf.py` and `Config.validate()` enforce a fatal `RuntimeError` if `GUNICORN_WORKERS > 1` is set without `RATE_LIMIT_BACKEND=redis` and `REDIS_URL`.
- **Database:** Neon Serverless PostgreSQL (`psycopg2` `ThreadedConnectionPool(minconn=1, maxconn=10)`) with mandatory TLS (`?sslmode=require`).
- **External AI & Code Execution:** Google Gemini (`google-genai` SDK, `AI_PROVIDER=gemini`, default `gemini-3.1-flash-lite`, bounded retries/timeout, `OLLAMA_FALLBACK_ENABLED=false` in production) and **Self-Hosted Judge0 CE v1.13.1 via Docker** ([docker-compose.judge0.yml](file:///D:/Prep_AI/docker-compose.judge0.yml)) communicating asynchronously via `POST /submissions?base64_encoded=false` + `GET /submissions/{token}`. No RapidAPI keys or paid third-party sandbox subscriptions are used.
- **Session Recordings:** Disabled by default in production (`RECORDINGS_ENABLED=false`) so interviews run in local browser telemetry mode (`voiceAnalytics.js` + `cameraAnalytics.js`) with zero ephemeral-disk media loss.

---

## 2. Production Environment Variable Checklist

### Backend (`backend/.env` / Secrets Manager — NEVER expose in frontend or Git)

| Variable | Required in Prod | Recommended / Default | Purpose |
|---|---|---|---|
| `ENVIRONMENT` | Yes | `production` | Enables strict secret validation, disables debug, disables localhost CORS, sets prod defaults |
| `SECRET_KEY` | Yes | Random >= 32 bytes | HS256 JWT signing for access and reset tokens; startup fails if weak/missing |
| `DATABASE_URL` | Yes | `postgresql://...sslmode=require` | Neon PostgreSQL connection string with TLS |
| `GEMINI_API_KEY` | Yes | Server secret | Google Gemini structured & streaming inference |
| `AI_PROVIDER` | Yes | `gemini` | Primary AI provider (`gemini` or `ollama`) |
| `OLLAMA_FALLBACK_ENABLED` | No | `false` | Keep `false` in cloud deployments without local Ollama daemon |
| `GOOGLE_CLIENT_ID` | Yes (if OAuth enabled) | OAuth Web Client ID | Backend `id_token.verify_oauth2_token` audience check (must match `VITE_GOOGLE_CLIENT_ID`) |
| `JUDGE0_API_URL` | Yes (for Coding Dojo) | `http://localhost:2358` (host) or `http://judge0-server:2358` (Docker) | Self-hosted Judge0 CE base URL (no RapidAPI credentials required) |
| `JUDGE0_REQUEST_TIMEOUT` | No | `15` | Per-HTTP request timeout (seconds) |
| `JUDGE0_POLL_INTERVAL` | No | `0.5` | Seconds between `GET /submissions/{token}` polls |
| `JUDGE0_MAX_POLL_ATTEMPTS` | No | `20` | Bounded max polling attempts |
| `ALLOWED_ORIGINS` | Yes | Exact `https://...` origin(s) | Comma-separated allowed browser origins (localhost filtered out in prod) |
| `FRONTEND_URL` | Yes | `https://...` | Frontend base URL for password reset links & CORS |
| `TRUST_PROXY_COUNT` | Yes behind LB/CDN | `1` (number of trusted hops) | Prevents `X-Forwarded-For` IP spoofing in rate limiters |
| `GUNICORN_WORKERS` | Yes | `1` | Single worker when `RATE_LIMIT_BACKEND=memory` |
| `GUNICORN_THREADS` | No | `8` | `gthread` worker concurrency threads |
| `RATE_LIMIT_BACKEND` | No | `memory` (`redis` if workers > 1) | Rate limiter storage backend |
| `RECORDINGS_ENABLED` | No | `false` | Server-side `.webm` recording upload flag (enable only with persistent storage) |
| `RECORDING_RETENTION_DAYS` | No | `30` | Retention window for cleanup when recordings are enabled |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD`, `MAIL_USE_TLS` | Required for reset email | SMTP credentials | Password reset link delivery (secret tokens are never logged) |

### Frontend (Build-Time Public Variables Only — NO Secrets)
- `VITE_API_URL`: HTTPS backend origin (if served on a different origin than the static frontend)
- `VITE_GOOGLE_CLIENT_ID`: Public Google OAuth Client ID matching backend `GOOGLE_CLIENT_ID`

---

## 3. Health-Check & Verification Procedure

1. **Container Startup Gate:** `Config.validate()` validates `SECRET_KEY`, `DATABASE_URL`, and `GUNICORN_WORKERS` vs `RATE_LIMIT_BACKEND` before binding. `init_db()` applies idempotent schema setup (`CREATE TABLE IF NOT EXISTS` and safe `ADD COLUMN IF NOT EXISTS`).
2. **HTTP Liveness Probe:**
   - Endpoint: `GET /api/health`
   - Expected Response (`200 OK`): `{"status": "production-ready", "ai": "active", "recordings_enabled": false}`
3. **Post-Deploy Authenticated Smoke Checks (using dedicated test account):**
   - Sign up + log in (`POST /api/auth/signup`, `POST /api/auth/login`) -> verify `GET /api/auth/me` returns HTTP `200`.
   - Upload a test resume (`POST /api/resume/score`) -> verify HTTP `200` with distinct `score` and `deterministic_match`.
   - Start & complete a short mock interview -> verify persisted report via `GET /api/interview/session/<id>/report`.
   - Run a Coding Dojo challenge (`dsa_1`, `action="run"` then `"submit"`) -> verify real Judge0 pass/fail output and `/api/coding/leaderboard` update.
   - Verify admin metrics (`GET /api/metrics` with admin JWT -> `200`; candidate JWT -> `403`).

---

## 4. Logging & Error Monitoring Requirements

- Structured JSON request/application logging is emitted to `stdout` (`JsonFormatter` in `backend/utils/middleware.py`) and captured by Gunicorn `accesslog = "-"` and `errorlog = "-"`.
- **Secret Hygiene:** Password reset URLs/tokens, `SECRET_KEY`, `DATABASE_URL`, `GEMINI_API_KEY`, `JUDGE0_RAPIDAPI_KEY`, and raw upstream exception strings are redacted from logs and HTTP client responses; error handlers log exception class names (`type(exc).__name__`).
- **Recommended Cloud Alarms:** Alert on HTTP `5xx` spike, sustained HTTP `503` (`ai_unavailable` / `sandbox_unavailable`) rate, HTTP `429` surge on `/api/auth/*`, and health probe failures.

---

## 5. Database Backup & Recovery Procedure (Neon PostgreSQL)

1. **Pre-Release Backup / Restore Point:** Before any deployment or schema update, record a Neon branch snapshot / point-in-time restore point in the Neon console (or export schema + data backup via `pg_dump` over TLS outside production traffic).
2. **Schema Safety:** Startup `extensions.init_db()` executes only idempotent `CREATE TABLE IF NOT EXISTS` and `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` statements; destructive `DROP`/`TRUNCATE` operations are never run automatically.
3. **Recovery:** In the event of data corruption, stop write traffic, restore to the pre-release Neon branch / timestamp snapshot, verify table row counts (`users`, `interviews`, `resumes`, `coding_submissions`, `ai_usage`), and point `DATABASE_URL` to the recovered endpoint if branching was used.

---

## 6. Rollback Procedure

1. **Application Rollback:** Keep the previous known-good container image digest and previous `frontend/dist` release bundle tagged.
2. **Steps:**
   - Re-point the load balancer / service definition to the previous container image tag (`GUNICORN_WORKERS=1`, matching environment variables) and previous static frontend release.
   - Because Phase 1–5 changes preserve backward-compatible database schemas (no destructive migrations), code rollback does not require destructive database downgrades.
   - Verify `GET /api/health` (`200 OK`) and smoke-check `/api/auth/me` and `/api/coding/challenges`.

---

## 7. Known Limitations & Release Risks

- **Single-Worker Throughput Ceiling:** Running `GUNICORN_WORKERS=1` (`threads=8`) eliminates cross-worker rate-limit/cache bypass without Redis, but vertical scaling is bounded by one Python process; horizontal scaling requires setting `RATE_LIMIT_BACKEND=redis` + `REDIS_URL`.
- **Disabled Recording Storage by Default:** `RECORDINGS_ENABLED=false` disables `.webm` upload/playback to prevent data loss on ephemeral containers; enabling persistent recordings later requires S3/EFS integration.
- **Partial Coding Dojo Coverage:** `15` of `50` Coding Dojo challenges have verified `test_cases` and harnesses (`execution_available: true`); `35` remaining/variant challenges are intentionally marked `execution_available: false`.
- **External API Dependency:** Gemini quotas/latency and RapidAPI Judge0 availability/rate limits directly affect AI and Coding Dojo operations (handled gracefully via `429`/`503`/`504` responses without fabricating scores).

---

## 8. Self-Hosted Judge0 CE Docker Operations

### Architecture & Isolation
- **Compose File:** `docker-compose.judge0.yml`
- **Services:** `judge0-server` (`judge0/judge0:1.13.1`), `judge0-worker` (`judge0/judge0:1.13.1`), `judge0-db` (`postgres:16.2-alpine`), and `judge0-redis` (`redis:7.2.4-alpine`).
- **Isolation Guarantees:**
  - `judge0-db` and `judge0-redis` run strictly on the `judge0_internal` (`internal: true`) bridge network for Judge0's own Resque job queue (`PrepAI` backend still uses Neon PostgreSQL + `RATE_LIMIT_BACKEND=memory`).
  - `judge0-worker` runs `privileged: true` for Judge0's `isolate` cgroup sandbox ONLY on `judge0_internal` (no internet egress).
  - `judge0-server` binds only to `127.0.0.1:2358:2358` on the host and joins `prepai_net` so backend containers reach `http://judge0-server:2358`.

### Startup & Shutdown
```bash
# 1. Create local Judge0 config with strong DB/Redis passwords (gitignored)
cp judge0/judge0.conf.example judge0/judge0.conf

# 2. Start Judge0 stack standalone (host backend uses JUDGE0_API_URL=http://localhost:2358)
docker compose -f docker-compose.judge0.yml --env-file judge0/judge0.conf up -d

# OR start combined with PrepAI cluster (backend uses JUDGE0_API_URL=http://judge0-server:2358)
docker compose -f docker-compose.yml -f docker-compose.judge0.yml --env-file judge0/judge0.conf up -d

# Shutdown (preserves persistent DB/Redis volumes)
docker compose -f docker-compose.judge0.yml --env-file judge0/judge0.conf down
```

### Health Verification
- Container health checks: `docker compose -f docker-compose.judge0.yml ps`
- HTTP language catalog check: `curl -fsS http://127.0.0.1:2358/languages`

### Troubleshooting
- **Docker Daemon Stopped (Windows):** Ensure Docker Desktop / `com.docker.service` is running before `docker compose up`.
- **Cgroup v1 Requirement on Linux Hosts (`isolate` error):** Official Judge0 v1.13.1 workers require Linux `cgroup v1` (`systemd.unified_cgroup_hierarchy=0` kernel parameter on Ubuntu 22.04 LTS hosts). Hosts running pure `cgroup v2` (including default WSL2 without v1 hierarchy support) may fail sandboxed `isolate` execution in `judge0-worker` unless running on a `cgroup v1`-enabled Linux host.
- **Port `2358` Conflict:** Confirm nothing else listens on `127.0.0.1:2358` before startup.
