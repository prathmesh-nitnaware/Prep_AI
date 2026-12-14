import copy
import io
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import jwt
import pytest
from flask import Flask
from psycopg2.extras import Json

# Ensure backend is importable regardless of working directory
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

# Minimal test environment before importing app modules
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("SECRET_KEY", "test_phase2_secret_key_for_unit_tests_32chars")
os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/prepai_test")

# Stub ThreadedConnectionPool before importing extensions so offline tests don't dial Postgres
import psycopg2.pool


class _StubPool:
    def __init__(self, *args, **kwargs):
        pass

    def getconn(self):
        return None

    def putconn(self, conn, close=False):
        pass


psycopg2.pool.ThreadedConnectionPool = _StubPool

from config import Config
import extensions
import routes.interview as interview_routes
import services.ai.orchestrator  # loads submodule into sys.modules
import utils.auth_helpers as auth_helpers
from services.ai.exceptions import AIProviderUnavailableError, AIValidationError
from services.ai.gemini_service import AIResult, TokenUsage
from services.ai.orchestrator import calculate_interview_scores
from services.ai.schemas import validate_answer_evaluation, validate_final_report

orchestrator_mod = sys.modules["services.ai.orchestrator"]


def _unwrap_json(val):
    if isinstance(val, Json):
        return copy.deepcopy(val.adapted)
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return val
    return copy.deepcopy(val)


class _FakeCursor:
    def __init__(self, store):
        self.store = store
        self._rows = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def fetchone(self):
        return copy.deepcopy(self._rows[0]) if self._rows else None

    def fetchall(self):
        return copy.deepcopy(self._rows)

    def execute(self, sql, params=None):
        params = params or ()
        normalized = " ".join(sql.strip().split())
        low = normalized.lower()
        self._rows = []
        self.rowcount = 0

        # ── USERS ────────────────────────────────────────────────────────────
        if "from users where email = %s" in low:
            email = str(params[0]).strip().lower()
            user = self.store["users_by_email"].get(email)
            if user:
                self._rows = [dict(user)]
                self.rowcount = 1
            return

        if "from users where id = %s" in low:
            uid = str(params[0]).strip()
            for user in self.store["users_by_email"].values():
                if str(user["id"]) == uid:
                    self._rows = [dict(user)]
                    self.rowcount = 1
                    break
            return

        # ── AI USAGE ─────────────────────────────────────────────────────────
        if low.startswith("insert into ai_usage"):
            self.store["ai_usage"].append({"sql": normalized, "params": params})
            self.rowcount = 1
            return

        # ── INTERVIEWS INSERT ────────────────────────────────────────────────
        if low.startswith("insert into interviews"):
            cols_part = normalized[normalized.find("(") + 1:normalized.find(")")]
            cols = [c.strip() for c in cols_part.split(",")]
            vals_start = low.find("values (") + len("values (")
            vals_end = normalized.find(")", vals_start)
            val_tokens = [v.strip() for v in normalized[vals_start:vals_end].split(",")]
            row = {
                "id": str(uuid.uuid4()),
                "user_id": None,
                "role": None,
                "experience": None,
                "focus": None,
                "difficulty": "Medium",
                "status": "active",
                "overall_score": None,
                "category_scores": {},
                "evaluation_status": "completed",
                "report": None,
                "questions": [],
                "answers": [],
                "interview_state": {},
                "strategy": {},
                "resume_context": "",
                "recording_url": "",
                "job_description": "",
                "created_at": datetime.now(timezone.utc),
            }
            p_idx = 0
            for col, tok in zip(cols, val_tokens):
                if tok == "%s":
                    row[col] = _unwrap_json(params[p_idx])
                    p_idx += 1
                elif "[]" in tok:
                    row[col] = []
                elif "{}" in tok:
                    row[col] = {}
            row["id"] = str(row["id"])
            row["user_id"] = str(row["user_id"])
            self.store["interviews"][row["id"]] = row
            self._rows = [dict(row)]
            self.rowcount = 1
            return

        # ── INTERVIEWS SELECT ────────────────────────────────────────────────
        if low.startswith("select") and "from interviews" in low:
            if "where id = %s and user_id = %s" in low:
                sid, uid = str(params[0]), str(params[1])
                row = self.store["interviews"].get(sid)
                if row and str(row["user_id"]) == uid:
                    self._rows = [dict(row)]
                    self.rowcount = 1
                return
            if "where id = %s" in low:
                sid = str(params[0])
                row = self.store["interviews"].get(sid)
                if row:
                    self._rows = [dict(row)]
                    self.rowcount = 1
                return
            if "where user_id = %s" in low:
                uid = str(params[0])
                matches = [dict(r) for r in self.store["interviews"].values() if str(r["user_id"]) == uid]
                matches.sort(key=lambda r: r["created_at"], reverse=True)
                self._rows = matches
                self.rowcount = len(matches)
                return

        # ── INTERVIEWS UPDATE ────────────────────────────────────────────────
        if low.startswith("update interviews set"):
            # Split SET ... WHERE ...
            set_idx = low.find(" set ") + 5
            where_idx = low.rfind(" where ")
            set_clause = normalized[set_idx:where_idx]
            where_clause = low[where_idx + 7:]

            assignments = [part.strip() for part in set_clause.split(",")]
            # Count %s placeholders in SET clause vs WHERE clause
            set_param_count = set_clause.count("%s")
            set_params = list(params[:set_param_count])
            where_params = list(params[set_param_count:])

            # Find target row(s)
            targets = []
            if "id = %s and user_id = %s" in where_clause:
                sid, uid = str(where_params[0]), str(where_params[1])
                row = self.store["interviews"].get(sid)
                if row and str(row["user_id"]) == uid:
                    targets.append(row)
            elif "id = %s" in where_clause:
                sid = str(where_params[0])
                row = self.store["interviews"].get(sid)
                if row:
                    targets.append(row)

            for row in targets:
                p_idx = 0
                for assign in assignments:
                    col, expr = [x.strip() for x in assign.split("=", 1)]
                    if "%s" in expr:
                        row[col] = _unwrap_json(set_params[p_idx])
                        p_idx += 1
                    elif expr.lower() == "null":
                        row[col] = None
                    elif expr.startswith("'") and expr.endswith("'"):
                        row[col] = expr[1:-1]
                self.rowcount += 1
            return

        # ── INTERVIEWS DELETE ────────────────────────────────────────────────
        if low.startswith("delete from interviews"):
            if "where id = %s and user_id = %s" in low:
                sid, uid = str(params[0]), str(params[1])
                row = self.store["interviews"].get(sid)
                if row and str(row["user_id"]) == uid:
                    del self.store["interviews"][sid]
                    self.rowcount = 1
                return

        raise AssertionError(f"Unhandled fake SQL query: {normalized} | params={params}")


class _FakeConn:
    def __init__(self, store):
        self.store = store
        self.closed = 0

    def cursor(self, cursor_factory=None):
        return _FakeCursor(self.store)

    def commit(self):
        pass

    def rollback(self):
        pass


class _FakeContextManager:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return _FakeConn(self.store)

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_token(email: str, user_id: str) -> str:
    payload = {
        "email": email,
        "user_id": user_id,
        "type": "access",
        "exp": int(time.time()) + 3600,
    }
    return jwt.encode(payload, Config.get_secret_key(), algorithm="HS256")


@pytest.fixture
def phase2_env(monkeypatch, tmp_path):
    user1_id = str(uuid.uuid4())
    user2_id = str(uuid.uuid4())
    store = {
        "users_by_email": {
            "candidate1@example.com": {
                "id": user1_id,
                "name": "Candidate One",
                "email": "candidate1@example.com",
                "role": "candidate",
            },
            "candidate2@example.com": {
                "id": user2_id,
                "name": "Candidate Two",
                "email": "candidate2@example.com",
                "role": "candidate",
            },
        },
        "interviews": {},
        "ai_usage": [],
    }

    def fake_get_db():
        return _FakeContextManager(store)

    monkeypatch.setattr(extensions, "get_db", fake_get_db)
    monkeypatch.setattr(interview_routes, "get_db", fake_get_db)
    monkeypatch.setattr(orchestrator_mod, "get_db", fake_get_db)
    monkeypatch.setattr(auth_helpers, "get_db", fake_get_db)

    recordings_dir = tmp_path / "recordings"
    recordings_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(interview_routes, "_recordings_dir", lambda: str(recordings_dir))

    ai_state = {
        "fail_types": set(),
        "calls": [],
    }

    def fake_ai(prompt, request_type, validator, **kwargs):
        ai_state["calls"].append(request_type)
        if request_type in ai_state["fail_types"]:
            raise AIProviderUnavailableError(f"Simulated AI failure for {request_type}")

        if request_type == "QUESTION_GENERATION":
            data = [
                {
                    "id": 1,
                    "question": "Design a rate limiter for a distributed API gateway.",
                    "question_type": "technical",
                    "difficulty": "Medium",
                    "topic": "System Design",
                    "expected_concepts": ["Token bucket", "Distributed counter"],
                },
                {
                    "id": 2,
                    "question": "Explain how PostgreSQL connection pooling prevents exhaustion.",
                    "question_type": "technical",
                    "difficulty": "Medium",
                    "topic": "Databases",
                    "expected_concepts": ["Pool sizing", "Stale connections"],
                },
                {
                    "id": 3,
                    "question": "Tell me about a time you resolved a production incident under pressure.",
                    "question_type": "behavioral",
                    "difficulty": "Medium",
                    "topic": "Incident Ownership",
                    "expected_concepts": ["Root cause analysis", "Communication"],
                },
            ]
        elif request_type == "ADAPTIVE_QUESTION":
            q_num = len([c for c in ai_state["calls"] if c == "ADAPTIVE_QUESTION"]) + 1
            data = {
                "id": q_num,
                "question": f"Adaptive question #{q_num}: Explain database connection pooling.",
                "question_type": "technical",
                "stage": "Core Technical Depth",
                "difficulty": 3,
                "topic": "Databases",
                "expected_concepts": ["Pool sizing", "Stale connection handling"],
            }
        elif request_type == "ANSWER_EVALUATION":
            data = {
                "technical_accuracy": 8,
                "depth": 8,
                "completeness": 8,
                "reasoning": 8,
                "clarity": 8,
                "relevance": 8,
                "technical_depth_level": 4,
                "feedback": "Strong explanation of token bucket and sliding window tradeoffs.",
                "strengths": ["Clear architecture", "Discussed race conditions"],
                "improvements": ["Mention failure fallback behavior"],
                "validated_skills": ["System Design"],
            }
        elif request_type == "FINAL_REPORT":
            data = {
                "summary": "Strong backend systems performance with clear architectural reasoning.",
                "strengths": ["Distributed systems fundamentals"],
                "improvements": ["Provide deeper failure-mode numbers"],
                "validated_skills": ["System Design"],
                "skills_requiring_validation": ["Consensus protocols"],
                "topics_to_review": ["Consensus protocols"],
                "recommendations": ["Practice quantifying throughput estimates"],
                "interview_readiness_level": "Interview Ready",
                "verdict": "Strong Candidate",
            }
        else:
            raise AssertionError(f"Unexpected request_type: {request_type}")

        validated = validator(data)
        return AIResult(
            data=validated,
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=25,
            provider_latency_ms=20,
            retry_delay_ms=0,
            retry_count=0,
            model_used="gemini-test",
            prompt_version="v1",
            provider="gemini",
            status="success",
        )

    monkeypatch.setattr(orchestrator_mod.gemini_service, "execute_structured_request", fake_ai)

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(interview_routes.interview_bp, url_prefix="/api/interview")
    client = app.test_client()

    return {
        "client": client,
        "store": store,
        "ai_state": ai_state,
        "recordings_dir": recordings_dir,
        "user1": {"id": user1_id, "token": _make_token("candidate1@example.com", user1_id)},
        "user2": {"id": user2_id, "token": _make_token("candidate2@example.com", user2_id)},
    }


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# ── 1. Schema Validation Tests ───────────────────────────────────────────────

def test_schema_validators_reject_incomplete_ai_payloads():
    with pytest.raises(AIValidationError):
        validate_answer_evaluation({"content_score": 80})

    with pytest.raises(AIValidationError):
        validate_answer_evaluation({})

    with pytest.raises(AIValidationError):
        validate_final_report({})

    with pytest.raises(AIValidationError):
        validate_final_report({"summary": "", "hiring_signal": "Strong"})


# ── 2. Lifecycle, Idempotency, Skipped & Extra-Question Tests ────────────────

def test_full_interview_lifecycle_and_duplicate_submit_idempotency(phase2_env):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])
    ai_calls = phase2_env["ai_state"]["calls"]

    # Initiate a 3-question interview (minimum clamped length)
    resp = client.post(
        "/api/interview/initiate",
        headers=h1,
        json={"role": "Backend Engineer", "experience": "Mid", "focus": "System Design", "question_count": 3},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    sid = body["session_id"]
    q1 = body["question"]
    assert q1["id"] == 1

    # Submit answer for Q1 with nested voice+camera signals
    sub1 = client.post(
        "/api/interview/submit",
        headers=h1,
        json={
            "session_id": sid,
            "question_id": q1["id"],
            "question": q1["question"],
            "answer": "I would use a distributed token bucket backed by Redis Lua scripts.",
            "signals": {
                "voice": {
                    "voice_available": True,
                    "voice_used": True,
                    "wpm": 140,
                    "filler_count": 1,
                    "prolonged_pauses": 0,
                    "total_speaking_seconds": 30,
                },
                "camera": {
                    "camera_available": True,
                    "eye_contact_pct": 88,
                    "face_presence_pct": 96,
                    "movement_stability": 90,
                },
            },
        },
    )
    assert sub1.status_code == 200
    fb1 = sub1.get_json()["feedback"]
    assert fb1["score"] == 80
    eval_calls_before = len([c for c in ai_calls if c == "ANSWER_EVALUATION"])

    # Duplicate submit for Q1 must be idempotent (0 extra AI calls)
    sub1_dup = client.post(
        "/api/interview/submit",
        headers=h1,
        json={
            "session_id": sid,
            "question_id": q1["id"],
            "question": q1["question"],
            "answer": "Duplicate attempt",
        },
    )
    assert sub1_dup.status_code == 200
    assert len([c for c in ai_calls if c == "ANSWER_EVALUATION"]) == eval_calls_before
    assert len(phase2_env["store"]["interviews"][sid]["answers"]) == 1

    # Request next question (index 0 -> question 2)
    nxt1 = client.post("/api/interview/next", headers=h1, json={"session_id": sid, "current_index": 0})
    assert nxt1.status_code == 200
    nxt1_json = nxt1.get_json()
    assert nxt1_json["done"] is False
    q2 = nxt1_json["question"]

    # Skip Q2 — must NOT call AI and must NOT fabricate a score
    ai_before_skip = len(ai_calls)
    sub2 = client.post(
        "/api/interview/submit",
        headers=h1,
        json={
            "session_id": sid,
            "question_id": q2["id"],
            "question": q2["question"],
            "skipped": True,
            "answer": "",
        },
    )
    assert sub2.status_code == 200
    assert len(ai_calls) == ai_before_skip
    fb2 = sub2.get_json()["feedback"]
    assert fb2["skipped"] is True
    assert fb2["score"] is None

    # Request next question (index 1 -> question 3)
    nxt2 = client.post("/api/interview/next", headers=h1, json={"session_id": sid, "current_index": 1})
    assert nxt2.status_code == 200
    nxt2_json = nxt2.get_json()
    assert nxt2_json["done"] is False
    q3 = nxt2_json["question"]

    # Skip Q3 as well (tests consecutive skipped flow & no extra question)
    sub3 = client.post(
        "/api/interview/submit",
        headers=h1,
        json={"session_id": sid, "question_id": q3["id"], "question": q3["question"], "skipped": True, "answer": ""},
    )
    assert sub3.status_code == 200

    # Request next beyond total_questions (current_index = 2 when total_questions = 3) -> must finish cleanly
    nxt_end = client.post("/api/interview/next", headers=h1, json={"session_id": sid, "current_index": 2})
    assert nxt_end.status_code == 200
    assert nxt_end.get_json()["done"] is True

    # Complete interview & fetch report
    comp = client.post("/api/interview/complete", headers=h1, json={"session_id": sid})
    assert comp.status_code == 200
    report = comp.get_json()["report"]
    assert report["questions_answered"] == 1
    assert report["questions_skipped"] == 2
    assert report["questions_total"] == 3
    assert len(report["answers"]) == 3
    assert report["role"] == "Backend Engineer"
    assert report["recording_available"] is False

    # Reload via GET /session/<id> for navigation/recovery
    sess_res = client.get(f"/api/interview/session/{sid}", headers=h1)
    assert sess_res.status_code == 200
    sess = sess_res.get_json()
    assert sess["status"] == "completed"
    assert "recording_url" not in sess
    assert sess["recording_available"] is False


def test_extra_question_prevented_even_when_answers_missing(phase2_env):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])

    resp = client.post("/api/interview/initiate", headers=h1, json={"role": "QA", "question_count": 3})
    sid = resp.get_json()["session_id"]

    # Even with 0 submitted answers, asking for next after last index (2 of 3) must return done=True
    nxt = client.post("/api/interview/next", headers=h1, json={"session_id": sid, "current_index": 2})
    assert nxt.status_code == 200
    assert nxt.get_json()["done"] is True


def test_empty_non_skipped_answer_rejected(phase2_env):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])

    resp = client.post("/api/interview/initiate", headers=h1, json={"role": "SWE", "question_count": 2})
    body = resp.get_json()

    sub = client.post(
        "/api/interview/submit",
        headers=h1,
        json={
            "session_id": body["session_id"],
            "question_id": body["question"]["id"],
            "question": body["question"]["question"],
            "skipped": False,
            "answer": "   ",
        },
    )
    assert sub.status_code == 400


# ── 3. Explicit AI Failure & Retry Recovery Tests ────────────────────────────

def test_ai_failures_return_503_without_orphan_or_fabricated_scores(phase2_env):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])
    ai_state = phase2_env["ai_state"]

    # Initiate failure -> 503 and 0 rows created
    ai_state["fail_types"].add("QUESTION_GENERATION")
    fail_init = client.post("/api/interview/initiate", headers=h1, json={"role": "SRE", "question_count": 2})
    assert fail_init.status_code == 503
    assert fail_init.get_json()["ai_unavailable"] is True
    assert len(phase2_env["store"]["interviews"]) == 0
    ai_state["fail_types"].clear()

    # Now initiate cleanly
    ok_init = client.post("/api/interview/initiate", headers=h1, json={"role": "SRE", "question_count": 2})
    sid = ok_init.get_json()["session_id"]
    q1 = ok_init.get_json()["question"]

    # Answer evaluation failure -> 503 and answer NOT overwritten with fake score
    ai_state["fail_types"].add("ANSWER_EVALUATION")
    fail_sub = client.post(
        "/api/interview/submit",
        headers=h1,
        json={"session_id": sid, "question_id": q1["id"], "question": q1["question"], "answer": "My answer"},
    )
    assert fail_sub.status_code == 503
    assert fail_sub.get_json()["evaluation_status"] == "unavailable"
    assert len(phase2_env["store"]["interviews"][sid]["answers"]) == 0
    ai_state["fail_types"].clear()

    # Retry submit succeeds and preserves user progress
    ok_sub = client.post(
        "/api/interview/submit",
        headers=h1,
        json={"session_id": sid, "question_id": q1["id"], "question": q1["question"], "answer": "My answer"},
    )
    assert ok_sub.status_code == 200
    assert len(phase2_env["store"]["interviews"][sid]["answers"]) == 1

    # Adaptive next question failure -> 503 (when next index isn't pre-generated)
    phase2_env["store"]["interviews"][sid]["questions"] = [q1]
    ai_state["fail_types"].add("ADAPTIVE_QUESTION")
    fail_nxt = client.post("/api/interview/next", headers=h1, json={"session_id": sid, "current_index": 0})
    assert fail_nxt.status_code == 503
    ai_state["fail_types"].clear()

    # Also test skipping after an adaptive hole doesn't crash prompt builder with None score
    ai_state["fail_types"].clear()
    nxt_ok = client.post("/api/interview/next", headers=h1, json={"session_id": sid, "current_index": 0})
    assert nxt_ok.status_code == 200
    q2_adapt = nxt_ok.get_json()["question"]
    assert client.post(
        "/api/interview/submit",
        headers=h1,
        json={"session_id": sid, "question_id": q2_adapt["id"], "question": q2_adapt["question"], "skipped": True, "answer": ""},
    ).status_code == 200
    nxt_after_skip = client.post("/api/interview/next", headers=h1, json={"session_id": sid, "current_index": 1})
    assert nxt_after_skip.status_code == 200

    # Final report failure -> 503 and does NOT persist fake report; retry succeeds
    ai_state["fail_types"].add("FINAL_REPORT")
    fail_comp = client.post("/api/interview/complete", headers=h1, json={"session_id": sid})
    assert fail_comp.status_code == 503
    assert phase2_env["store"]["interviews"][sid]["report"] is None
    ai_state["fail_types"].clear()

    ok_comp = client.post("/api/interview/complete", headers=h1, json={"session_id": sid})
    assert ok_comp.status_code == 200
    assert phase2_env["store"]["interviews"][sid]["report"] is not None


# ── 4. Telemetry & 85/15 Scoring Formula Tests ───────────────────────────────

def test_scoring_formula_respects_available_telemetry_without_fabrication():
    questions = [{"id": 1, "question": "Q1"}, {"id": 2, "question": "Q2"}]

    # Both voice and camera available -> 0.85 * content + 0.15 * delivery
    ans_both = [{
        "question_id": 1,
        "topic": "System Design",
        "skipped": False,
        "answer": "Distributed token bucket using atomic counters.",
        "feedback": {"score": 80, "clarity_score": 8.0, "technical_depth": 8.0, "relevance": 8.0},
        "signals": {
            "voice": {"voice_available": True, "words_spoken": 40, "wpm": 140, "filler_word_count": 0, "pause_count": 0},
            "camera": {"camera_available": True, "total_frames_analyzed": 25, "face_presence_pct": 100, "looking_away_pct": 0, "posture_stability_score": 100},
        },
    }]
    res_both = calculate_interview_scores(questions, ans_both)
    assert res_both["content_score"] == 80
    assert res_both["delivery_score"] > 0
    assert res_both["overall_score"] == round(0.85 * 80 + 0.15 * res_both["delivery_score"])
    assert res_both["competency_breakdown"]["behavioral_ownership"] is None  # no STAR score supplied

    # Voice-only: camera not collected, must compute delivery from voice without fabricating camera
    ans_voice_only = [{
        "question_id": 1,
        "topic": "APIs",
        "skipped": False,
        "answer": "Rate limit headers plus idempotency keys.",
        "feedback": {"score": 80, "clarity_score": 8.0, "technical_depth": 8.0, "relevance": 8.0},
        "signals": {
            "voice": {"voice_available": True, "words_spoken": 35, "wpm": 140, "filler_word_count": 0, "pause_count": 0},
            "camera": {"camera_available": False},
        },
    }]
    res_voice = calculate_interview_scores(questions, ans_voice_only)
    assert res_voice["delivery_score"] > 0
    assert res_voice["delivery_metrics"]["avg_face_presence_pct"] == 0
    assert res_voice["overall_score"] == round(0.85 * 80 + 0.15 * res_voice["delivery_score"])

    # Typed/offline mode: neither voice nor camera available -> 100% content, 0 delivery
    ans_offline = [{
        "question_id": 1,
        "topic": "Databases",
        "skipped": False,
        "answer": "Use bounded connection pools with health checks.",
        "feedback": {"score": 76, "clarity_score": 7.6, "technical_depth": 7.6, "relevance": 7.6},
        "signals": {
            "voice": {"voice_available": False},
            "camera": {"camera_available": False},
        },
    }]
    res_offline = calculate_interview_scores(questions, ans_offline)
    assert res_offline["content_score"] == 76
    assert res_offline["delivery_score"] == 0
    assert res_offline["overall_score"] == 76

    # All-skipped + topic without score guard -> overall_score == 0, no ZeroDivisionError
    res_no_score_topic = calculate_interview_scores(
        questions,
        [{"question_id": 1, "topic": "Caching", "skipped": False, "answer": "Draft", "feedback": {}}],
    )
    assert res_no_score_topic["session_trends"]["topic_breakdown"] == {}

    res_all_skipped = calculate_interview_scores(questions, [{"question_id": 1, "skipped": True, "feedback": {"score": None}}])
    assert res_all_skipped["overall_score"] == 0
    assert res_all_skipped["questions_skipped"] == 2
    assert res_all_skipped["questions_answered"] == 0


# ── 5. Recording Privacy, Validation, Ownership, Retention & Deletion Tests ──

def test_recording_consent_validation_ownership_and_retention(phase2_env, monkeypatch):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])
    h2 = _auth(phase2_env["user2"]["token"])

    sid = client.post("/api/interview/initiate", headers=h1, json={"role": "Backend", "question_count": 2}).get_json()["session_id"]

    # 1) Upload without consent -> 400
    valid_webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 128
    no_consent = client.post(
        "/api/interview/upload-recording",
        headers=h1,
        data={"session_id": sid, "consent": "false", "recording": (io.BytesIO(valid_webm), "test.webm", "video/webm")},
        content_type="multipart/form-data",
    )
    assert no_consent.status_code == 400

    # 2) Explicit consent accepted for owner, blocked (404) for user2
    assert client.post(f"/api/interview/session/{sid}/recording-consent", headers=h2, json={"consent": True}).status_code == 404
    assert client.post(f"/api/interview/session/{sid}/recording-consent", headers=h1, json={"consent": True}).status_code == 200

    # 3) Wrong extension / MIME / magic bytes / non-UUID -> rejected
    bad_ext = client.post(
        "/api/interview/upload-recording",
        headers=h1,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(valid_webm), "evil.exe", "video/webm")},
        content_type="multipart/form-data",
    )
    assert bad_ext.status_code == 400

    bad_magic = client.post(
        "/api/interview/upload-recording",
        headers=h1,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(b"NOTWEBM1234"), "fake.webm", "video/webm")},
        content_type="multipart/form-data",
    )
    assert bad_magic.status_code == 400

    bad_mime = client.post(
        "/api/interview/upload-recording",
        headers=h1,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(valid_webm), "clip.webm", "application/x-msdownload")},
        content_type="multipart/form-data",
    )
    assert bad_mime.status_code == 400

    # 4) Cross-user upload rejected (404)
    idor_upload = client.post(
        "/api/interview/upload-recording",
        headers=h2,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(valid_webm), "clip.webm", "video/webm")},
        content_type="multipart/form-data",
    )
    assert idor_upload.status_code == 404

    # 5) Valid owner upload succeeds and returns private API route
    ok_upload = client.post(
        "/api/interview/upload-recording",
        headers=h1,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(valid_webm), "clip.webm", "video/webm")},
        content_type="multipart/form-data",
    )
    assert ok_upload.status_code == 200
    assert ok_upload.get_json()["recording_url"] == f"/api/interview/session/{sid}/recording"

    # 6) Owner can fetch recording; other user receives 404
    assert client.get(f"/api/interview/session/{sid}/recording", headers=h2).status_code == 404
    with client.get(f"/api/interview/session/{sid}/recording", headers=h1) as owner_get:
        assert owner_get.status_code == 200
        assert owner_get.mimetype == "video/webm"
        assert "no-store" in owner_get.headers.get("Cache-Control", "")
        assert owner_get.data == valid_webm

    # 7) Retention expiry deletes old recording and returns 404
    files = list(phase2_env["recordings_dir"].glob(f"*_{sid}.webm"))
    assert len(files) == 1
    old_mtime = time.time() - (40 * 86400)
    os.utime(files[0], (old_mtime, old_mtime))
    monkeypatch.setattr(interview_routes, "RECORDING_RETENTION_DAYS", 30)
    expired_get = client.get(f"/api/interview/session/{sid}/recording", headers=h1)
    assert expired_get.status_code == 404
    assert not files[0].exists()

    # 8) Re-upload then DELETE /delete/<id> deletes recording file too
    reup = client.post(
        "/api/interview/upload-recording",
        headers=h1,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(valid_webm), "clip.webm", "video/webm")},
        content_type="multipart/form-data",
    )
    assert reup.status_code == 200
    assert len(list(phase2_env["recordings_dir"].glob(f"*_{sid}.webm"))) == 1

    # Other user cannot delete recording or interview
    assert client.delete(f"/api/interview/session/{sid}/recording", headers=h2).status_code == 404
    assert client.delete(f"/api/interview/delete/{sid}", headers=h2).status_code == 404

    del_res = client.delete(f"/api/interview/delete/{sid}", headers=h1)
    assert del_res.status_code == 200
    assert len(list(phase2_env["recordings_dir"].glob(f"*_{sid}.webm"))) == 0


# ── 6. Malformed Payload & Auth Boundaries ───────────────────────────────────

def test_malformed_payloads_and_auth_required(phase2_env):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])

    # Unauthenticated access rejected
    assert client.post("/api/interview/initiate", json={"role": "SWE"}).status_code == 401
    assert client.get(f"/api/interview/session/{uuid.uuid4()}").status_code == 401

    # Non-JSON / bad question_count / bad UUID rejected cleanly
    assert client.post("/api/interview/initiate", headers=h1, data="not-json", content_type="text/plain").status_code == 400
    assert client.post("/api/interview/initiate", headers=h1, json={"role": "SWE", "question_count": "abc"}).status_code == 400
    assert client.get("/api/interview/session/not-a-uuid", headers=h1).status_code == 404
    assert client.post("/api/interview/submit", headers=h1, json={"session_id": "not-a-uuid", "answer": "hi"}).status_code == 404
    assert client.post("/api/interview/next", headers=h1, json={"session_id": ""}).status_code == 400
    assert client.post("/api/interview/complete", headers=h1, json={}).status_code == 400
    assert client.post(f"/api/interview/session/{uuid.uuid4()}/recording-consent", headers=h1, json={"consent": "yes"}).status_code == 400


# ── 7. Path Security, Automatic Cleanup & Missing/Expired Edge Cases ─────────

def test_recording_path_traversal_and_malicious_filenames_blocked(phase2_env):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])
    rec_dir = str(phase2_env["recordings_dir"])

    sid = client.post("/api/interview/initiate", headers=h1, json={"role": "Security", "question_count": 3}).get_json()["session_id"]
    assert client.post(f"/api/interview/session/{sid}/recording-consent", headers=h1, json={"consent": True}).status_code == 200

    valid_webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 64
    for bad_name in ("../../etc/passwd.webm", "..\\..\\evil.webm", "nested/path.webm", ".webm", "   "):
        resp = client.post(
            "/api/interview/upload-recording",
            headers=h1,
            data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(valid_webm), bad_name, "video/webm")},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400

    # Helper-level containment checks must reject traversal and non-UUID segments
    with pytest.raises(ValueError):
        interview_routes._resolve_safe_path(rec_dir, "../outside.webm")
    with pytest.raises(ValueError):
        interview_routes._resolve_safe_path(rec_dir, "../../etc/passwd")
    with pytest.raises(ValueError):
        interview_routes._resolve_safe_path(rec_dir, ".")
    with pytest.raises(ValueError):
        interview_routes._recording_filepath("../evil", sid)
    with pytest.raises(ValueError):
        interview_routes._recording_filepath(phase2_env["user1"]["id"], "../evil")

    safe_path = interview_routes._recording_filepath(phase2_env["user1"]["id"], sid)
    assert os.path.commonpath([os.path.realpath(rec_dir), safe_path]) == os.path.realpath(rec_dir)


def test_automatic_retention_cleanup_survives_restart_and_clears_stale_session(phase2_env, monkeypatch):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])
    h2 = _auth(phase2_env["user2"]["token"])

    sid = client.post("/api/interview/initiate", headers=h1, json={"role": "Platform", "question_count": 3}).get_json()["session_id"]
    valid_webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 64

    up = client.post(
        "/api/interview/upload-recording",
        headers=h1,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(valid_webm), "session.webm", "video/webm")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 200
    assert client.get(f"/api/interview/session/{sid}", headers=h1).get_json()["recording_available"] is True
    assert client.get(f"/api/interview/session/{sid}", headers=h2).status_code == 404

    files = list(phase2_env["recordings_dir"].glob(f"*_{sid}.webm"))
    assert len(files) == 1

    # Simulate expiry across app restart
    old_mtime = time.time() - (45 * 86400)
    os.utime(files[0], (old_mtime, old_mtime))
    monkeypatch.setattr(interview_routes, "RECORDING_RETENTION_DAYS", 30)

    # Periodic opportunistic sweep triggers when interval has elapsed
    monkeypatch.setattr(interview_routes, "_LAST_CLEANUP_AT", -999999.0)
    sess_after_sweep = client.get(f"/api/interview/session/{sid}", headers=h1)
    assert sess_after_sweep.status_code == 200
    assert sess_after_sweep.get_json()["recording_available"] is False
    assert not files[0].exists()
    assert phase2_env["store"]["interviews"][sid]["recording_url"] == ""

    # Also verify main.create_app runs retention cleanup automatically on startup
    import main as app_main
    cleanup_calls = []
    monkeypatch.setattr(app_main, "init_db", lambda: None)
    monkeypatch.setattr(app_main, "_cleanup_expired_recordings", lambda: cleanup_calls.append(True) or 0)
    app_main.create_app()
    assert cleanup_calls == [True]


def test_missing_recording_file_handled_safely_on_get_and_delete(phase2_env):
    client = phase2_env["client"]
    h1 = _auth(phase2_env["user1"]["token"])

    sid = client.post("/api/interview/initiate", headers=h1, json={"role": "Infra", "question_count": 3}).get_json()["session_id"]
    valid_webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 64

    up = client.post(
        "/api/interview/upload-recording",
        headers=h1,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(valid_webm), "clip.webm", "video/webm")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 200

    # Simulate physical file removed out-of-band on disk
    for f in phase2_env["recordings_dir"].glob(f"*_{sid}.webm"):
        f.unlink()

    # GET recording returns 404 safely and clears stale DB reference
    assert client.get(f"/api/interview/session/{sid}/recording", headers=h1).status_code == 404
    assert phase2_env["store"]["interviews"][sid]["recording_url"] == ""

    # GET session reports unavailable and DELETE recording/session still return 200 safely
    assert client.get(f"/api/interview/session/{sid}", headers=h1).get_json()["recording_available"] is False
    assert client.delete(f"/api/interview/session/{sid}/recording", headers=h1).status_code == 200
    assert client.delete(f"/api/interview/delete/{sid}", headers=h1).status_code == 200
