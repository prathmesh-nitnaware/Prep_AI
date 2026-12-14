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
os.environ.setdefault("SECRET_KEY", "test_phase3_secret_key_for_unit_tests_32chars")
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
from services.ai.exceptions import AIServiceError, AIValidationError  # noqa: E402
from services.ai.gemini_service import AIResult, TokenUsage  # noqa: E402
from services.ai.schemas import validate_resume_analysis  # noqa: E402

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
            email = str(params[0]).strip().lower()
            user = self.store["users_by_email"].get(email)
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
            self.store["ai_usage"].append({"params": params})
            self.rowcount = 1
            return

        raise AssertionError(f"Unhandled SQL in F-01 test: {low}")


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


@pytest.fixture
def ats_env(monkeypatch):
    user_id = str(uuid.uuid4())
    store = {
        "users_by_email": {
            "candidate@example.com": {
                "id": user_id,
                "name": "ATS Candidate",
                "email": "candidate@example.com",
                "role": "candidate",
            }
        },
        "resumes": [],
        "ai_usage": [],
    }

    def fake_get_db():
        return _FakeContextManager(store)

    monkeypatch.setattr(extensions, "get_db", fake_get_db)
    monkeypatch.setattr(resume_routes, "get_db", fake_get_db)
    monkeypatch.setattr(orchestrator_mod, "get_db", fake_get_db)
    monkeypatch.setattr(auth_helpers, "get_db", fake_get_db)
    monkeypatch.setattr(resume_routes, "extract_text_from_file", lambda _path: "Built distributed APIs in Python and PostgreSQL.")

    usage_calls = []

    def fake_record_ai_usage(request_type, result=None, **kwargs):
        usage_calls.append({"request_type": request_type, "result": result, **kwargs})

    monkeypatch.setattr(resume_routes, "record_ai_usage", fake_record_ai_usage)

    token = jwt.encode(
        {"email": "candidate@example.com", "user_id": user_id, "type": "access", "exp": int(time.time()) + 3600},
        Config.get_secret_key(),
        algorithm="HS256",
    )

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(resume_routes.resume_bp, url_prefix="/api/resume")

    return {
        "client": app.test_client(),
        "headers": {"Authorization": f"Bearer {token}"},
        "store": store,
        "usage_calls": usage_calls,
    }


# ── Schema Validation Regression Tests ───────────────────────────────────────

def test_validate_resume_analysis_rejects_empty_and_missing_required_fields():
    with pytest.raises(AIValidationError):
        validate_resume_analysis({})

    with pytest.raises(AIValidationError):
        validate_resume_analysis([])

    # Missing score
    with pytest.raises(AIValidationError):
        validate_resume_analysis({"summary": "Strong backend experience."})

    # Missing or blank summary
    with pytest.raises(AIValidationError):
        validate_resume_analysis({"score": 82})

    with pytest.raises(AIValidationError):
        validate_resume_analysis({"ats_score": 82, "summary": "   "})

    with pytest.raises(AIValidationError):
        validate_resume_analysis({"score": 82, "summary": None})


def test_validate_resume_analysis_rejects_boolean_and_malformed_types():
    with pytest.raises(AIValidationError):
        validate_resume_analysis({"score": True, "summary": "Summary"})

    with pytest.raises(AIValidationError):
        validate_resume_analysis({"ats_score": False, "summary": "Summary"})

    with pytest.raises(AIValidationError):
        validate_resume_analysis({"score": "not-a-number", "summary": "Summary"})

    with pytest.raises(AIValidationError):
        validate_resume_analysis({
            "score": 80,
            "summary": "Valid summary",
            "category_scores": {"technical_skills_match": True},
        })

    with pytest.raises(AIValidationError):
        validate_resume_analysis({
            "score": 80,
            "summary": "Valid summary",
            "category_scores": "bad-type",
        })


def test_validate_resume_analysis_accepts_valid_payload_without_derived_subscore_fabrication():
    res = validate_resume_analysis({
        "ats_score": 84,
        "summary": "Solid backend experience in PostgreSQL and Python.",
        "category_scores": {"technical_skills_match": 90},
        "extracted_skills": ["Python", "PostgreSQL"],
        "strengths": ["Production database indexing"],
        "improvements": ["Quantify p95 latency impact"],
        "missing_keywords": ["Kubernetes"],
        "bullet_improvements": [{"original": "Built APIs", "optimized": "Built REST APIs handling 5k RPS"}],
    })
    assert res["score"] == 84
    assert res["ats_score"] == 84
    assert res["summary"] == "Solid backend experience in PostgreSQL and Python."
    assert res["category_scores"]["technical_skills_match"] == 90
    # Missing sub-scores must NOT be fabricated using ats_score +/- offsets
    assert res["category_scores"]["experience_relevance"] is None
    assert res["category_scores"]["quantified_impact"] is None
    assert res["category_scores"]["formatting_ats_parseability"] is None

    # Legitimate 0 score is preserved rather than coerced to default
    zero_res = validate_resume_analysis({"score": 0, "summary": "No relevant match found."})
    assert zero_res["score"] == 0
    assert zero_res["ats_score"] == 0


# ── Route Failure & DB Persistence Regression Tests ──────────────────────────

@pytest.mark.parametrize(
    "exc, expected_validation_failed",
    [
        (AIServiceError("upstream provider error with sensitive trace"), False),
        (AIValidationError("invalid json structure from provider"), True),
    ],
)
def test_score_resume_returns_503_and_does_not_persist_or_fabricate_on_ai_failure(
    ats_env, monkeypatch, exc, expected_validation_failed
):
    def failing_ai(*args, **kwargs):
        raise exc

    monkeypatch.setattr(resume_routes.gemini_service, "execute_structured_request", failing_ai)

    resp = ats_env["client"].post(
        "/api/resume/score",
        headers=ats_env["headers"],
        data={
            "role": "Backend Engineer",
            "resume": (io.BytesIO(b"%PDF-1.4\nfake pdf bytes"), "resume.pdf", "application/pdf"),
        },
        content_type="multipart/form-data",
    )

    assert resp.status_code == 503
    body = resp.get_json()
    assert body == {
        "error": "AI resume evaluation is temporarily unavailable.",
        "ai_unavailable": True,
    }
    assert "score" not in body
    assert "ats_score" not in body
    assert "missing_keywords" not in body
    assert "strengths" not in body
    assert len(ats_env["store"]["resumes"]) == 0
    assert len(ats_env["usage_calls"]) == 1
    assert ats_env["usage_calls"][0]["status"] == "unavailable"
    assert ats_env["usage_calls"][0].get("validation_failed", False) is expected_validation_failed


def test_score_resume_persists_valid_ai_evaluation(ats_env, monkeypatch):
    def ok_ai(prompt, request_type, validator, **kwargs):
        validated = validator({
            "score": 81,
            "summary": "Strong Python/PostgreSQL alignment with minor Kubernetes gap.",
            "category_scores": {
                "technical_skills_match": 85,
                "experience_relevance": 80,
                "quantified_impact": 75,
                "formatting_ats_parseability": 88,
            },
            "extracted_skills": ["Python", "PostgreSQL"],
            "missing_keywords": ["Kubernetes"],
            "strengths": ["Clear API architecture"],
            "improvements": ["Add cluster orchestration experience"],
        })
        return AIResult(
            data=validated,
            usage=TokenUsage(input_tokens=120, output_tokens=60, total_tokens=180),
            latency_ms=42,
            provider_latency_ms=35,
            retry_delay_ms=0,
            retry_count=0,
            model_used="gemini-test",
            prompt_version="resume_scoring_v2",
            provider="gemini",
            status="success",
        )

    monkeypatch.setattr(resume_routes.gemini_service, "execute_structured_request", ok_ai)

    resp = ats_env["client"].post(
        "/api/resume/score",
        headers=ats_env["headers"],
        data={
            "role": "Backend Engineer",
            "resume": (io.BytesIO(b"%PDF-1.4\nvalid pdf bytes"), "resume.pdf", "application/pdf"),
        },
        content_type="multipart/form-data",
    )

    assert resp.status_code == 200
    body = resp.get_json()
    assert body["score"] == 81
    assert body["ats_score"] == 81
    assert body["category_scores"]["technical_skills_match"] == 85
    assert len(ats_env["store"]["resumes"]) == 1
    assert ats_env["store"]["resumes"][0]["score"] == 81
    assert ats_env["store"]["resumes"][0]["summary"] == "Strong Python/PostgreSQL alignment with minor Kubernetes gap."
    assert len(ats_env["usage_calls"]) == 1
    assert ats_env["usage_calls"][0]["result"].status == "success"
