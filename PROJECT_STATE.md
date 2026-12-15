# Prep AI | Project Status Report
**Date**: December 14, 2026
**Status**: Phase 1–5 Engineering Remediation Complete (Pending Live Credentials & Online Verification)

## 1. Project Overview
Prep AI is a technical interview preparation platform providing AI-assisted mock interviews, deterministic + AI-assisted ATS resume evaluation, and sandboxed Coding Dojo algorithm execution.

---

## 2. Core Architecture
The project is a consolidated monorepo:

- **Frontend**: `/frontend` — React 18 + Vite single-page application using Axios interceptors (`frontend/src/services/api.js`) and Monaco Editor for coding challenges.
- **Backend**: `/backend` — Flask REST API + `flask-sock` WebSocket streaming served via Gunicorn (`gunicorn.conf.py`: single `gthread` worker, 8 threads, `workers=1` default) connected to Neon PostgreSQL (`psycopg2` `ThreadedConnectionPool`).
- **ML / Delivery Analytics**: Client-side voice (`voiceAnalytics.js`) and camera (`cameraAnalytics.js`) telemetry computed in the browser; server-side scoring combines `0.85 * content_score + 0.15 * delivery_score` when hardware telemetry is present, or `100%` content score in typed fallback mode.
- **Session Recordings**: Feature-flagged via `RECORDINGS_ENABLED` (defaults to `false` in `ENVIRONMENT=production` to prevent ephemeral filesystem data loss; `true` in local dev with explicit consent, path containment, ownership checks, and `RECORDING_RETENTION_DAYS=30` physical cleanup).

---

## 3. Key Functional Modules
### Mock Interview Engine
A 5-stage adaptive interview flow grounded in candidate profile, resume text, and optional job description (`routes/interview.py`, `services/ai/orchestrator.py`):
- **Row-Locked Concurrency**: PostgreSQL `SELECT ... FOR UPDATE` protects answer submission idempotency, skip tracking, question ceiling enforcement, and cached report generation.
- **Explicit Failure States**: AI outages propagate HTTP `503` (`ai_unavailable: true`) instead of fabricating scores.

### Resume Intelligence (ATS)
Analyze `.pdf`, `.docx`, and `.txt` resumes (`utils/resume_parser.py` via PyMuPDF, bounded stdlib OOXML ZIP extraction, and text decoding, up to `10MB`):
- **Deterministic Matching**: `services/ats_matcher.py` extracts canonical skills with punctuation-safe boundary matching (`C++`, `C#`, `Node.js`, `Java` vs `JavaScript`) and computes JD keyword overlap separately from Gemini's ATS score.

### Coding Dojo
- **Self-Hosted Docker Judge0 Execution**: `app/services/judge_service.py` executes code asynchronously against a self-hosted Judge0 CE v1.13.1 Docker stack (`docker-compose.judge0.yml`) via `JUDGE0_API_URL` (`POST /submissions?base64_encoded=false` + `GET /submissions/{token}` polling; zero RapidAPI dependency and no local code execution in Flask).
- **Verified Challenge Suite**: `15` canonical challenges (`60` test cases) are verified executable (`execution_available: true`); `35` remaining/variant challenges are intentionally marked `execution_available: false`. Hidden test cases are stripped from public endpoints, and leaderboard points (`COUNT(DISTINCT challenge_id) * 500`) require Judge0 verification.

---

## 4. Technical Stack
### Frontend
- React 18, Vite, Vanilla CSS, Lucide React, Framer Motion, Axios, `@react-oauth/google`, `@monaco-editor/react`.

### Backend
- Flask, `flask-cors`, `flask-sock`, Gunicorn (`gthread`), Neon PostgreSQL (`psycopg2-binary`), PyJWT, Google Auth (`google-auth`), Google GenAI SDK (`google-genai`), Ollama (optional non-production fallback), PyMuPDF (`fitz`), Requests.

---

## 5. Engineering Remediation Status
- **Phase 1 & 1.1 — Critical Security Remediation (`Complete`)**: Backend Google ID token verification, production `SECRET_KEY` / debug / CORS / XFF hardening, strict `Bearer` + `access` JWT validation, admin RBAC, reset-token replay protection (`used_reset_jti` + DB `pwd_fp`).
- **Phase 2 — Interview Lifecycle, Telemetry, Reporting & Recording Privacy (`Complete`)**: Sequential submission, duplicate/skip/ceiling guards, `0.85/0.15` scoring, consent-gated `.webm` retention + traversal protection.
- **Phase 3 — AI Orchestration & Provider Reliability (`Complete`)**: Central `gemini_service` with timeouts, bounded retries, strict schema validators, no fake fallbacks on ATS/Coding/Chatbot/WebSocket, token/cost telemetry.
- **Phase 4A & 4B — ATS Deterministic Matching & Self-Hosted Judge0 Execution (`Complete`)**: Boundary-aware JD skill matching + self-hosted Docker Judge0 CE (`JUDGE0_API_URL`) async submission/polling across 15 verified challenges.
- **Pre-Phase 5 & Phase 5 — Audit, Blockers & Integration/Release Readiness (`Complete — Code Verified`)**: Admin ID/stats fixes, `.docx`/`.txt` parser support, multipart size caps, `workers=1` single-process security enforcement, `RECORDINGS_ENABLED=false` production default, full-app E2E regression tests, `docker-compose.judge0.yml`, and `docs/DEPLOYMENT_AND_OPERATIONS.md`.
