import io
import os
import sys
import time
import uuid

import jwt
import psycopg2.pool
import pytest
from flask import Flask

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("SECRET_KEY", "test_phase4_ats_secret_key_min_32_bytes_ok")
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
import routes.resume_score as resume_routes  # noqa: E402
import utils.auth_helpers as auth_helpers  # noqa: E402
from services.ai.gemini_service import AIResult, TokenUsage  # noqa: E402
from services.ats_matcher import analyze_resume_vs_jd, extract_canonical_skills  # noqa: E402

orchestrator_mod = sys.modules["services.ai.orchestrator"]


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
        return dict(self._rows[0]) if self._rows else None

    def execute(self, sql, params=None):
        params = params or ()
        low = " ".join(sql.strip().split()).lower()
        self._rows = []
        self.rowcount = 0

        if "from users where email = %s" in low:
            user = self.store["users_by_email"].get(str(params[0]).strip().lower())
            if user:
                self._rows = [dict(user)]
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

        if low.startswith("insert into ai_usage"):
            self.store["ai_usage"].append(params)
            self.rowcount = 1
            return

        raise AssertionError(f"Unhandled SQL in Phase 4 ATS test: {low}")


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


def test_deterministic_skill_boundaries_and_aliases():
    # 'javascript' must NOT falsely match 'Java'; 'mongo'/'good' must NOT falsely match 'Go'
    skills = extract_canonical_skills("Built fast UIs with JavaScript, React.js, MongoDB, and Postgres.")
    assert "JavaScript" in skills
    assert "React" in skills
    assert "MongoDB" in skills
    assert "PostgreSQL" in skills
    assert "Java" not in skills
    assert "Go" not in skills

    # Punctuation-heavy skills match accurately
    punct_skills = extract_canonical_skills("Systems in C++, C#, Node.js, CI/CD, and K8s.")
    assert set(punct_skills) == {"C++", "C#", "Node.js", "CI/CD", "Kubernetes"}


def test_deterministic_resume_vs_jd_matching_and_no_fabrication():
    # Exact 2/4 = 50% match
    res = analyze_resume_vs_jd(
        resume_text="Built RESTful services with Python and PostgreSQL deployed via Docker.",
        job_description="Looking for Backend Engineer with Python, PostgreSQL, Redis, Kubernetes.",
    )
    assert res["available"] is True
    assert res["method"] == "deterministic_keyword_match_v1"
    assert res["jd_keyword_count"] == 4
    assert res["matched_keywords"] == ["Python", "PostgreSQL"]
    assert res["missing_keywords"] == ["Redis", "Kubernetes"]
    assert res["match_percentage"] == 50
    assert "Docker" in res["resume_skills"]

    # Zero match gives exact 0% rather than fabricated score
    zero_res = analyze_resume_vs_jd(
        resume_text="Designed marketing brochures and printed flyers.",
        job_description="Need Rust and Kafka experience.",
    )
    assert zero_res["available"] is True
    assert zero_res["matched_keywords"] == []
    assert zero_res["missing_keywords"] == ["Rust", "Kafka"]
    assert zero_res["match_percentage"] == 0

    # No canonical JD keywords -> available=False, match_percentage=None (never invents JD requirements)
    empty_jd = analyze_resume_vs_jd(
        resume_text="Python FastAPI PostgreSQL",
        job_description="Looking for a motivated self-starter",
        target_role="Software Engineer",
    )
    assert empty_jd["available"] is False
    assert empty_jd["jd_keyword_count"] == 0
    assert empty_jd["match_percentage"] is None
    assert empty_jd["matched_keywords"] == []
    assert empty_jd["missing_keywords"] == []


def test_resume_score_route_returns_separate_deterministic_and_ai_fields_and_rejects_empty_text(monkeypatch):
    user_id = str(uuid.uuid4())
    store = {
        "users_by_email": {
            "ats@example.com": {"id": user_id, "name": "ATS User", "email": "ats@example.com", "role": "candidate"}
        },
        "resumes": [],
        "ai_usage": [],
    }
    monkeypatch.setattr(extensions, "get_db", lambda: _FakeContextManager(store))
    monkeypatch.setattr(resume_routes, "get_db", lambda: _FakeContextManager(store))
    monkeypatch.setattr(orchestrator_mod, "get_db", lambda: _FakeContextManager(store))
    monkeypatch.setattr(auth_helpers, "get_db", lambda: _FakeContextManager(store))
    monkeypatch.setattr(resume_routes, "record_ai_usage", lambda *a, **kw: None)

    token = jwt.encode(
        {"email": "ats@example.com", "user_id": user_id, "type": "access", "exp": int(time.time()) + 3600},
        Config.get_secret_key(),
        algorithm="HS256",
    )
    headers = {"Authorization": f"Bearer {token}"}

    app = Flask(__name__)
    app.register_blueprint(resume_routes.resume_bp, url_prefix="/api/resume")
    client = app.test_client()

    # Empty extracted text -> 400 without calling AI
    ai_called = []
    monkeypatch.setattr(resume_routes, "extract_text_from_file", lambda _p: "   ")
    monkeypatch.setattr(
        resume_routes.gemini_service,
        "execute_structured_request",
        lambda *a, **kw: ai_called.append(True),
    )
    empty_res = client.post(
        "/api/resume/score",
        headers=headers,
        data={"role": "Backend", "resume": (io.BytesIO(b"%PDF-1.4\nblank"), "blank.pdf", "application/pdf")},
        content_type="multipart/form-data",
    )
    assert empty_res.status_code == 400
    assert len(ai_called) == 0

    # Valid resume + JD returns distinct deterministic_match alongside AI score
    monkeypatch.setattr(
        resume_routes,
        "extract_text_from_file",
        lambda _p: "Developed Python FastAPI backends backed by PostgreSQL and Docker.",
    )

    def ok_ai(prompt, request_type, validator, **kwargs):
        validated = validator({
            "score": 82,
            "summary": "Strong Python/FastAPI backend fit.",
            "category_scores": {
                "technical_skills_match": 85,
                "experience_relevance": 80,
                "quantified_impact": 75,
                "formatting_ats_parseability": 88,
            },
            "extracted_skills": ["Python", "FastAPI"],
            "missing_keywords": ["Kubernetes"],
            "strengths": ["Clear API focus"],
            "improvements": ["Add cluster operations metrics"],
        })
        return AIResult(
            data=validated,
            usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150),
            latency_ms=30,
            provider_latency_ms=25,
            retry_delay_ms=0,
            retry_count=0,
            model_used="gemini-test",
            prompt_version="resume_scoring_v2",
            provider="gemini",
            status="success",
        )

    monkeypatch.setattr(resume_routes.gemini_service, "execute_structured_request", ok_ai)

    ok_res = client.post(
        "/api/resume/score",
        headers=headers,
        data={
            "role": "Backend Engineer",
            "job_description": "Python, FastAPI, PostgreSQL, Kubernetes",
            "resume": (io.BytesIO(b"%PDF-1.4\ncontent"), "cv.pdf", "application/pdf"),
        },
        content_type="multipart/form-data",
    )
    assert ok_res.status_code == 200
    body = ok_res.get_json()
    assert body["evaluation_source"] == "ai"
    assert body["score"] == 82
    assert body["deterministic_match"]["available"] is True
    assert body["deterministic_match"]["match_percentage"] == 75  # 3 of 4 deterministic JD keywords matched
    assert body["deterministic_match"]["matched_keywords"] == ["Python", "FastAPI", "PostgreSQL"]
    assert body["deterministic_match"]["missing_keywords"] == ["Kubernetes"]
    assert body["score_breakdown_meta"]["keyword_match_source"] == "deterministic_keyword_match_v1"
    assert len(store["resumes"]) == 1
