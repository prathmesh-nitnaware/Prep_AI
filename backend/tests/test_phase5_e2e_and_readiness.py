"""
Phase 5 Integration & Security Regression Suite:
Exercises the full Flask WSGI application (`main.create_app()`) end-to-end across all 12 user journeys,
security boundaries, production configuration enforcement, and failure-mode guarantees.
External integrations (Neon SQL, Gemini API, Judge0 RapidAPI, Google OAuth) are explicitly mocked.
"""
import io
import json
import os
import sys
import time
import uuid
import zipfile
from datetime import datetime, timezone

import jwt
import psycopg2.pool
import pytest

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("SECRET_KEY", "phase5_test_secret_key_minimum_32_bytes_length")
os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/prepai_test")


class _StubPool:
    def __init__(self, *args, **kwargs):
        pass

    def getconn(self):
        return None

    def putconn(self, conn, close=False):
        pass


psycopg2.pool.ThreadedConnectionPool = _StubPool

from config import Config  # noqa: E402
import extensions  # noqa: E402
extensions.init_db = lambda: None  # Prevent DB schema execution during module-level create_app() import
import main as main_mod  # noqa: E402
import models.user_model as user_model  # noqa: E402
import routes.admin as admin_routes  # noqa: E402
import routes.auth as auth_routes  # noqa: E402
import routes.chatbot as chatbot_routes  # noqa: E402
import routes.coding as coding_routes  # noqa: E402
import routes.interview as interview_routes  # noqa: E402
import routes.profile as profile_routes  # noqa: E402
import routes.resume_score as resume_routes  # noqa: E402
import utils.auth_helpers as auth_helpers  # noqa: E402
import app.services.judge_service as judge_mod  # noqa: E402
from services.ai.exceptions import AIServiceError  # noqa: E402
from services.ai.gemini_service import AIResult, TokenUsage  # noqa: E402

orchestrator_mod = sys.modules["services.ai.orchestrator"]


class _FullAppFakeCursor:
    def __init__(self, store):
        self.store = store
        self._rows = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def fetchone(self):
        return dict(self._rows[0]) if self._rows else None

    def fetchall(self):
        return [dict(r) for r in self._rows]

    def execute(self, sql, params=None):
        params = params or ()
        low = " ".join(sql.strip().split()).lower()
        self._rows = []
        self.rowcount = 0

        if "insert into users" in low:
            uid = str(uuid.uuid4())
            rec = {
                "id": uid,
                "name": params[0],
                "email": str(params[1]).strip().lower(),
                "password_hash": params[2],
                "role": "candidate",
                "is_verified": True,
                "email_verified": True,
                "onboarding_completed": False,
                "bio": "",
                "github": "",
                "linkedin": "",
                "website": "",
                "education": "",
                "current_job": "",
                "target_job": "",
                "resume_filename": None,
                "resume_data": None,
                "resume_text": "",
                "resume_updated_at": None,
                "created_at": datetime.now(timezone.utc),
            }
            self.store["users_by_email"][rec["email"]] = rec
            self.store["users_by_id"][uid] = rec
            self._rows = [dict(rec)]
            self.rowcount = 1
            return

        if "from users where email = %s" in low:
            u = self.store["users_by_email"].get(str(params[0]).strip().lower())
            if u:
                self._rows = [dict(u)]
                self.rowcount = 1
            return

        if "from users where id = %s" in low:
            u = self.store["users_by_id"].get(str(params[0]))
            if u:
                self._rows = [dict(u)]
                self.rowcount = 1
            return

        if low.startswith("update users set is_verified = true"):
            email = str(params[0]).strip().lower()
            if email in self.store["users_by_email"]:
                self.store["users_by_email"][email]["is_verified"] = True
                self.store["users_by_email"][email]["email_verified"] = True
                self.rowcount = 1
            return

        if low.startswith("update users set password_hash = %s where email = %s"):
            email = str(params[1]).strip().lower()
            if email in self.store["users_by_email"]:
                self.store["users_by_email"][email]["password_hash"] = params[0]
                self.rowcount = 1
            return

        if low.startswith("update users set resume_filename = null"):
            uid = str(params[0])
            if uid in self.store["users_by_id"]:
                u = self.store["users_by_id"][uid]
                u.update({"resume_filename": None, "resume_data": None, "resume_text": None, "resume_updated_at": None})
                self.rowcount = 1
            return

        if low.startswith("update users set "):
            # Generic update_user_fields
            set_part = sql.split("SET ", 1)[1].split(" WHERE ", 1)[0]
            cols = [c.split("=")[0].strip() for c in set_part.split(",")]
            uid = str(params[-1])
            u = self.store["users_by_id"].get(uid)
            if u:
                for col, val in zip(cols, params[:-1]):
                    u[col] = val
                self.rowcount = 1
            return

        if low.startswith("insert into resumes"):
            self.store["resumes"].append({
                "user_id": params[0],
                "role": params[1],
                "score": params[2],
                "summary": params[3],
            })
            self.rowcount = 1
            return

        if low.startswith("insert into interviews"):
            sid = str(uuid.uuid4())
            rec = {
                "id": sid,
                "user_id": str(params[0]),
                "role": params[1],
                "experience": params[2],
                "focus": params[3],
                "difficulty": params[4],
                "status": params[5],
                "questions": json.loads(params[6]),
                "answers": [],
                "interview_state": json.loads(params[7]),
                "strategy": json.loads(params[8]),
                "resume_context": params[9],
                "job_description": params[10],
                "overall_score": None,
                "category_scores": {},
                "report": None,
                "recording_url": "",
                "created_at": datetime.now(timezone.utc),
            }
            self.store["interviews"][sid] = rec
            self._rows = [dict(rec)]
            self.rowcount = 1
            return

        if "from interviews" in low and "where id = %s and user_id = %s" in low:
            sid, uid = str(params[0]), str(params[1])
            rec = self.store["interviews"].get(sid)
            if rec and rec["user_id"] == uid:
                self._rows = [dict(rec)]
                self.rowcount = 1
            return

        if "from interviews" in low and "where user_id = %s" in low:
            uid = str(params[0])
            rows = [dict(r) for r in self.store["interviews"].values() if r["user_id"] == uid]
            rows.sort(key=lambda r: r["created_at"], reverse=True)
            self._rows = rows
            self.rowcount = len(rows)
            return

        if "from coding_submissions where user_id = %s" in low:
            uid = str(params[0])
            rows = [dict(s) for s in self.store["coding_submissions"] if s["user_id"] == uid]
            self._rows = rows
            self.rowcount = len(rows)
            return

        if low.startswith("delete from interviews where id = %s and user_id = %s"):
            sid, uid = str(params[0]), str(params[1])
            rec = self.store["interviews"].get(sid)
            if rec and rec["user_id"] == uid:
                del self.store["interviews"][sid]
                self.rowcount = 1
            return

        if low.startswith("update interviews set"):
            sid, uid = str(params[-2]), str(params[-1])
            rec = self.store["interviews"].get(sid)
            if not rec or rec["user_id"] != uid:
                return
            if "answers = %s" in low:
                rec["answers"] = json.loads(params[0])
                rec["interview_state"] = json.loads(params[1])
            elif "questions = %s" in low:
                rec["questions"] = json.loads(params[0])
                rec["interview_state"] = json.loads(params[1])
            elif "report = %s" in low:
                rec["report"] = json.loads(params[0])
                rec["overall_score"] = params[1]
                rec["category_scores"] = json.loads(params[2])
                rec["status"] = "completed"
                rec["evaluation_status"] = "completed"
            elif "recording_url = %s" in low:
                rec["recording_url"] = params[0]
                rec["interview_state"] = json.loads(params[1])
            elif "recording_url = ''" in low:
                rec["recording_url"] = ""
                if len(params) == 3:
                    rec["interview_state"] = json.loads(params[0])
            elif "set interview_state = %s" in low:
                rec["interview_state"] = json.loads(params[0])
            self.rowcount = 1
            return

        if low.startswith("insert into coding_submissions"):
            self.store["coding_submissions"].append({
                "id": str(uuid.uuid4()),
                "user_id": str(params[0]),
                "challenge_id": params[1],
                "code": params[2],
                "success": params[3],
                "clarity_score": params[4],
                "confidence_score": params[5],
                "feedback": params[6],
                "created_at": datetime.now(timezone.utc),
            })
            self.rowcount = 1
            return

        if "from coding_submissions cs join users u" in low:
            solved = {}
            for sub in self.store["coding_submissions"]:
                if sub["success"] is True:
                    solved.setdefault(str(sub["user_id"]), set()).add(sub["challenge_id"])
            rows = [
                {
                    "name": self.store["users_by_id"][uid]["name"],
                    "challenges_solved": len(cids),
                    "score": len(cids) * 500,
                }
                for uid, cids in solved.items()
            ]
            rows.sort(key=lambda r: r["score"], reverse=True)
            self._rows = rows[:20]
            self.rowcount = len(self._rows)
            return

        if "select count(*) as total from users" in low:
            cnt = sum(1 for u in self.store["users_by_email"].values() if u["role"] != "admin")
            self._rows = [{"total": cnt}]
            self.rowcount = 1
            return

        if "group by to_char" in low:
            self._rows = []
            return

        if "from users u left join interviews" in low:
            rows = [dict(u) for u in self.store["users_by_email"].values() if u["role"] != "admin"]
            for r in rows:
                r["interviews_count"] = sum(1 for iv in self.store["interviews"].values() if iv["user_id"] == r["id"])
                scores = [iv["overall_score"] for iv in self.store["interviews"].values() if iv["user_id"] == r["id"] and iv["overall_score"] is not None]
                r["average_score"] = sum(scores) / len(scores) if scores else 0
                r["problems_solved"] = len({cs["challenge_id"] for cs in self.store["coding_submissions"] if cs["user_id"] == r["id"] and cs["success"]})
            self._rows = rows
            self.rowcount = len(rows)
            return

        if low.startswith("insert into ai_usage"):
            self.store["ai_usage"].append({"params": params})
            self.rowcount = 1
            return

        raise AssertionError(f"Unhandled SQL in Phase 5 full E2E store: {low}")


class _FakeConn:
    def __init__(self, store):
        self.store = store
        self.closed = 0

    def cursor(self, cursor_factory=None):
        return _FullAppFakeCursor(self.store)

    def commit(self):
        pass

    def rollback(self):
        pass


class _FakeCtx:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return _FakeConn(self.store)

    def __exit__(self, *a):
        return False


def _make_docx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def _make_pdf_bytes(text: str) -> bytes:
    import fitz
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    return doc.tobytes()


@pytest.fixture
def prod_app_env(monkeypatch):
    judge_mod.clear_language_cache()

    store = {
        "users_by_email": {},
        "users_by_id": {},
        "interviews": {},
        "resumes": [],
        "coding_submissions": [],
        "ai_usage": [],
    }
    # Pre-seed an admin account (must sign in via password, never via Google OAuth)
    from werkzeug.security import generate_password_hash
    admin_id = str(uuid.uuid4())
    admin_rec = {
        "id": admin_id,
        "name": "Platform Admin",
        "email": "admin@prepai.local",
        "password_hash": generate_password_hash("AdminPass123!"),
        "role": "admin",
        "is_verified": True,
        "email_verified": True,
        "onboarding_completed": True,
        "created_at": datetime.now(timezone.utc),
    }
    store["users_by_email"][admin_rec["email"]] = admin_rec
    store["users_by_id"][admin_id] = admin_rec

    ctx_factory = lambda: _FakeCtx(store)
    for mod in (
        extensions,
        user_model,
        auth_helpers,
        orchestrator_mod,
        interview_routes,
        profile_routes,
        resume_routes,
        coding_routes,
        admin_routes,
    ):
        if hasattr(mod, "get_db"):
            monkeypatch.setattr(mod, "get_db", ctx_factory)

    monkeypatch.setattr(extensions, "init_db", lambda: None)
    monkeypatch.setattr(main_mod, "init_db", lambda: None)
    monkeypatch.setattr(interview_routes, "_cleanup_expired_recordings", lambda *a, **k: 0)
    monkeypatch.setattr(auth_routes, "send_password_reset_email", lambda email, tok: store.setdefault("reset_tokens", []).append((email, tok)))

    # Configure realistic production-mode environment (1 worker, recordings off, TLS Neon, strict CORS)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SECRET_KEY", "prod_phase5_super_secret_key_over_32_bytes_1234")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@ep-db.neon.tech/prepai?sslmode=require")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "phase5-test-client.apps.googleusercontent.com")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://app.prepai.example")
    monkeypatch.setenv("FRONTEND_URL", "https://app.prepai.example")
    monkeypatch.setenv("GUNICORN_WORKERS", "1")
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "memory")
    monkeypatch.delenv("RECORDINGS_ENABLED", raising=False)

    # Clear shared rate limiter/cache state for isolated deterministic test execution
    from utils.middleware import _rate_limiter, _auth_rate_limiter, _cache
    _auth_rate_limiter._buckets.clear()
    _rate_limiter._buckets.clear()
    _cache._store.clear()

    # Deterministic AI mock simulating real schema outputs across all AI request types
    def fake_ai(prompt, request_type, validator, **kwargs):
        if request_type == "QUESTION_GENERATION":
            payload = [
                {"id": 1, "question": "Explain PostgreSQL indexing.", "topic": "Databases", "difficulty": "Medium", "question_type": "technical", "intent": "fundamentals"},
                {"id": 2, "question": "Describe scaling API rate limiters.", "topic": "Systems", "difficulty": "Medium", "question_type": "system_design", "intent": "tradeoffs"},
                {"id": 3, "question": "Tell me about resolving an outage.", "topic": "Ownership", "difficulty": "Medium", "question_type": "behavioral", "intent": "behavioral"},
            ]
        elif request_type == "ANSWER_EVALUATION":
            payload = {
                "relevance": 8, "technical_accuracy": 8, "depth": 8, "completeness": 8, "reasoning": 8, "clarity": 8,
                "technical_depth_level": 4,
                "feedback": "Clear explanation covering B-Tree vs GIN indexes.",
                "strengths": ["Clear trade-offs"], "improvements": ["Mention write amplification"],
                "recommended_next_action": "continue",
            }
        elif request_type == "FINAL_REPORT":
            payload = {
                "summary": "Solid backend fundamentals across SQL, distributed limits, and STAR communication.",
                "key_strengths": ["Strong PostgreSQL knowledge"], "growth_areas": ["Add latency numbers"],
                "interview_readiness_level": "Interview Ready", "hiring_recommendation": "Strong Hire",
            }
        elif request_type == "RESUME_SCORING":
            payload = {
                "score": 88,
                "summary": "Strong Python & PostgreSQL alignment.",
                "category_scores": {"technical_skills_match": 90, "experience_relevance": 85, "quantified_impact": 84, "formatting_ats_parseability": 92},
                "extracted_skills": ["Python", "PostgreSQL", "Docker"],
                "missing_keywords": ["Kubernetes"],
                "strengths": ["Quantified backend throughput wins"],
                "improvements": ["Highlight Kubernetes operations"],
                "items_to_delete": [],
            }
        elif request_type == "CODING_EVALUATION":
            payload = {
                "correctness_status": "likely_correct",
                "logical_correctness": "Single-pass hash map lookup computes complement indices accurately.",
                "potential_bugs": [],
                "edge_cases": ["Empty input", "Duplicate elements"],
                "time_complexity": "O(n)",
                "space_complexity": "O(n)",
                "code_quality": "Concise, readable variable naming.",
                "clarity_score": 9,
                "confidence_score": 9,
                "uncertainty_note": "",
                "feedback": "Optimal O(N) dictionary lookup.",
                "suggestions": [],
                "corrected_approach": "Current hash map approach is optimal.",
            }
        elif request_type == "CHATBOT_ASSIST":
            payload = {"reply": "You can start a mock interview from the Interview Setup page."}
        else:
            raise AssertionError(f"Unexpected request_type={request_type}")

        return AIResult(
            data=validator(payload),
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=12, provider_latency_ms=10, retry_delay_ms=0, retry_count=0,
            model_used="gemini-test", prompt_version="v2", provider="gemini", status="success",
        )

    for target_svc in (orchestrator_mod.gemini_service, coding_routes.gemini_service, resume_routes.gemini_service, chatbot_routes.gemini_service):
        monkeypatch.setattr(target_svc, "execute_structured_request", fake_ai)

    app = main_mod.create_app()
    app.config["TESTING"] = True
    return {"app": app, "client": app.test_client(), "store": store}


def test_full_end_to_end_12_journeys_and_security_regressions(prod_app_env, monkeypatch):
    client = prod_app_env["client"]
    store = prod_app_env["store"]

    # ── Prod Config & Health Check ──
    assert prod_app_env["app"].config["DEBUG"] is False
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.get_json()["recordings_enabled"] is False
    assert health.headers["X-Content-Type-Options"] == "nosniff"
    assert health.headers["X-Frame-Options"] == "SAMEORIGIN"

    # CORS restricts localhost in production and permits configured https origin
    bad_cors = client.options("/api/auth/login", headers={"Origin": "http://localhost:5173"})
    assert "Access-Control-Allow-Origin" not in bad_cors.headers
    assert client.options("/api/unmatched-preflight", headers={"Origin": "http://localhost:5173"}).status_code == 403
    ok_cors = client.options("/api/auth/login", headers={"Origin": "https://app.prepai.example"})
    assert ok_cors.status_code == 200
    assert ok_cors.headers["Access-Control-Allow-Origin"] == "https://app.prepai.example"

    # ── Journey 1: Registration & Login ──
    weak_pw = client.post("/api/auth/signup", json={"name": "Cand A", "email": "canda@test.io", "password": "short"})
    assert weak_pw.status_code == 400
    signup = client.post("/api/auth/signup", json={"name": "Cand A", "email": "canda@test.io", "password": "Password123"})
    assert signup.status_code == 201
    bad_login = client.post("/api/auth/login", json={"email": "canda@test.io", "password": "WrongPassword1"})
    assert bad_login.status_code == 401
    assert bad_login.headers["Cache-Control"] == "no-store"

    login = client.post("/api/auth/login", json={"email": "canda@test.io", "password": "Password123"})
    assert login.status_code == 200
    cand_token = login.get_json()["token"]
    h_cand = {"Authorization": f"Bearer {cand_token}"}

    # Raw token without Bearer scheme must be rejected
    assert client.get("/api/auth/me", headers={"Authorization": cand_token}).status_code == 401
    assert client.get("/api/auth/me", headers=h_cand).status_code == 200

    # ── Journey 2: Google OAuth (Candidate ok, Admin blocked) ──
    monkeypatch.setattr(
        auth_routes.id_token,
        "verify_oauth2_token",
        lambda tok, _req, audience=None: (
            {"iss": "https://accounts.google.com", "aud": audience, "email": "oauth_cand@test.io", "email_verified": True, "sub": "g-123", "name": "OAuth User"}
            if tok == "valid-oauth"
            else {"iss": "https://accounts.google.com", "aud": audience, "email": "admin@prepai.local", "email_verified": True, "sub": "g-admin", "name": "Fake Admin"}
        ),
    )
    oauth_ok = client.post("/api/auth/google", json={"credential": "valid-oauth"})
    assert oauth_ok.status_code == 200
    h_oauth = {"Authorization": f"Bearer {oauth_ok.get_json()['token']}"}
    assert client.post("/api/auth/google", json={"credential": "try-admin"}).status_code == 403

    # ── Journey 3: Dashboard & Profile Management ──
    assert client.get("/api/dashboard/", headers=h_cand).status_code == 200
    assert client.put("/api/profile/update", headers=h_cand, json={"target_job": "Senior Backend Engineer", "role": "admin"}).status_code == 200
    assert client.get("/api/auth/me", headers=h_cand).get_json()["user"]["role"] == "candidate"
    up_docx = client.post(
        "/api/profile/resume/upload",
        headers=h_cand,
        data={"resume": (io.BytesIO(_make_docx_bytes("Python PostgreSQL Docker Kubernetes")), "cv.docx")},
        content_type="multipart/form-data",
    )
    assert up_docx.status_code == 200
    assert client.get("/api/profile/resume/get", headers=h_cand).get_json()["has_resume"] is True

    # ── Journey 4: Resume Upload & ATS Analysis ──
    assert client.post(
        "/api/resume/score",
        headers=h_cand,
        data={"resume": (io.BytesIO(b"MZ_BAD"), "malware.exe"), "job_description": "Python"},
        content_type="multipart/form-data",
    ).status_code == 400
    ats_ok = client.post(
        "/api/resume/score",
        headers=h_cand,
        data={"resume": (io.BytesIO(_make_pdf_bytes("Python PostgreSQL Docker")), "cv.pdf"), "job_description": "Python PostgreSQL Kubernetes"},
        content_type="multipart/form-data",
    )
    assert ats_ok.status_code == 200
    ats_json = ats_ok.get_json()
    assert ats_json["score"] == 88
    assert ats_json["deterministic_match"]["matched_keywords"] == ["Python", "PostgreSQL"]
    assert ats_json["deterministic_match"]["missing_keywords"] == ["Kubernetes"]

    # ── Journeys 5, 6, 7, 11: Interview Initiation -> Answering -> Report (Recordings Disabled) ──
    assert client.get("/api/interview/recording-config", headers=h_cand).get_json()["recordings_enabled"] is False
    init_res = client.post("/api/interview/initiate", headers=h_cand, json={"role": "Backend Engineer", "question_count": 3})
    assert init_res.status_code == 200
    init_data = init_res.get_json()
    sid = init_data["session_id"]
    assert init_data["recordings_enabled"] is False
    # Opt-in recording rejected with 403 when disabled, but interview proceeds uninterrupted
    assert client.post(f"/api/interview/session/{sid}/recording-consent", headers=h_cand, json={"consent": True}).status_code == 403
    assert client.post("/api/interview/upload-recording", headers=h_cand, data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(b"\x1a\x45\xdf\xa3x"), "a.webm")}, content_type="multipart/form-data").status_code == 403

    q1 = init_data["question"]
    ans1 = client.post("/api/interview/submit", headers=h_cand, json={"session_id": sid, "question": q1, "answer": "Use B-Tree and GIN indexes carefully.", "signals": {"voice": {"voice_available": True, "words_spoken": 45, "wpm": 135, "filler_word_count": 0}, "camera": {"camera_available": True, "total_frames_analyzed": 10, "face_presence_pct": 95, "looking_away_pct": 5, "posture_stability_score": 90}}})
    assert ans1.status_code == 200
    nxt2 = client.post("/api/interview/next", headers=h_cand, json={"session_id": sid, "current_index": 0}).get_json()["question"]
    assert client.post("/api/interview/submit", headers=h_cand, json={"session_id": sid, "question": nxt2, "answer": "Use Redis token bucket across replicas."}).status_code == 200
    nxt3 = client.post("/api/interview/next", headers=h_cand, json={"session_id": sid, "current_index": 1}).get_json()["question"]
    assert client.post("/api/interview/submit", headers=h_cand, json={"session_id": sid, "question": nxt3, "skipped": True, "answer": ""}).status_code == 200
    assert client.post("/api/interview/next", headers=h_cand, json={"session_id": sid, "current_index": 2}).get_json()["done"] is True

    # User B cannot access User A's session/report (IDOR protection)
    assert client.get(f"/api/interview/session/{sid}", headers=h_oauth).status_code == 404
    assert client.get(f"/api/interview/session/{sid}/report", headers=h_oauth).status_code == 404

    comp = client.post("/api/interview/complete", headers=h_cand, json={"session_id": sid})
    assert comp.status_code == 200
    rep = client.get(f"/api/interview/session/{sid}/report", headers=h_cand).get_json()["report"]
    assert rep["questions_answered"] == 2
    assert rep["questions_skipped"] == 1
    assert rep["overall_score"] == round(0.85 * rep["content_score"] + 0.15 * rep["delivery_score"])

    # ── Journeys 8 & 9: Coding Dojo Gemini AI Analysis + No Fabricated Leaderboard Rewards ──
    monkeypatch.delenv("JUDGE0_API_URL", raising=False)
    monkeypatch.setattr(Config, "JUDGE0_API_URL", "")
    challenges = client.get("/api/coding/challenges", headers=h_cand).get_json()
    assert len(challenges) == 50
    assert all("test_cases" not in c and c.get("analysis_available") is True for c in challenges)
    analyze_resp = client.post("/api/coding/submit", headers=h_cand, json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "analyze"})
    assert analyze_resp.status_code == 200 and analyze_resp.get_json()["execution_performed"] is False
    assert len(store["coding_submissions"]) == 0
    sub_resp = client.post("/api/coding/submit", headers=h_cand, json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "submit"})
    assert sub_resp.status_code == 200 and sub_resp.get_json()["leaderboard_awarded"] is False
    assert client.get("/api/coding/leaderboard", headers=h_cand).get_json() == []

    # ── Journey 10: Chatbot + Failure Propagation ──
    assert "Interview Setup" in client.post("/api/chatbot/ask", headers=h_cand, json={"message": "How do I start?"}).get_json()["reply"]
    monkeypatch.setattr(chatbot_routes.gemini_service, "execute_structured_request", lambda *a, **k: (_ for _ in ()).throw(AIServiceError("down")))
    chat_down = client.post("/api/chatbot/ask", headers=h_cand, json={"message": "Help"})
    assert chat_down.status_code == 503 and chat_down.get_json()["ai_unavailable"] is True

    # ── Journey 12: Expired Session, RBAC, Admin, Password Reset Replay ──
    assert client.get("/api/admin/users", headers=h_cand).status_code == 403
    assert client.get("/api/metrics", headers=h_cand).status_code == 403

    admin_login = client.post("/api/auth/login", json={"email": "admin@prepai.local", "password": "AdminPass123!"})
    assert admin_login.status_code == 200
    h_admin = {"Authorization": f"Bearer {admin_login.get_json()['token']}"}
    assert client.get("/api/metrics", headers=h_admin).status_code == 200
    users_list = client.get("/api/admin/users", headers=h_admin).get_json()["users"]
    cand_row = next(u for u in users_list if u["email"] == "canda@test.io")
    assert client.get(f"/api/admin/user/{cand_row['id']}/activity", headers=h_admin).status_code == 200

    # Reset token cannot be used as access token, and cannot be replayed twice
    assert client.post("/api/auth/forgot-password", json={"email": "canda@test.io"}).status_code == 200
    _em, reset_tok = store["reset_tokens"][-1]
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {reset_tok}"}).status_code == 401
    assert client.post("/api/auth/reset-password", json={"token": reset_tok, "password": "NewPassword123"}).status_code == 200
    assert client.post("/api/auth/reset-password", json={"token": reset_tok, "password": "NewPassword456"}).status_code == 400

    expired_jwt = jwt.encode({"email": "canda@test.io", "type": "access", "exp": int(time.time()) - 10}, Config.get_secret_key(), algorithm="HS256")
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired_jwt}"}).status_code == 401
