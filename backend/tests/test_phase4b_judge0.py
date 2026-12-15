"""
Phase 4B Regression Tests: Hosted Judge0 CE Integration via RapidAPI.
All Judge0 HTTP calls (/languages, POST /submissions, GET /submissions/{token}) are mocked.
"""
import os
import sys
import time
import uuid

import jwt
import psycopg2.pool
import pytest
import requests
from flask import Flask

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("SECRET_KEY", "test_phase4b_judge0_secret_key_32_bytes_min")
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
import routes.coding as coding_routes  # noqa: E402
import utils.auth_helpers as auth_helpers  # noqa: E402
import app.services.judge_service as judge_mod  # noqa: E402
from services.ai.gemini_service import AIResult, TokenUsage  # noqa: E402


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

    def fetchall(self):
        return [dict(r) for r in self._rows]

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

        if low.startswith("insert into coding_submissions"):
            self.store["coding_submissions"].append({
                "user_id": params[0],
                "challenge_id": params[1],
                "code": params[2],
                "success": params[3],
                "clarity_score": params[4],
                "confidence_score": params[5],
                "feedback": params[6],
            })
            self.rowcount = 1
            return

        if "from coding_submissions cs join users u" in low:
            solved_by_user = {}
            for sub in self.store["coding_submissions"]:
                if sub["success"] is True:
                    uid = str(sub["user_id"])
                    solved_by_user.setdefault(uid, set()).add(sub["challenge_id"])

            rows = []
            for uid, cids in solved_by_user.items():
                name = self.store["users_by_id"][uid]["name"]
                solved_cnt = len(cids)
                rows.append({
                    "name": name,
                    "challenges_solved": solved_cnt,
                    "score": solved_cnt * 500,
                })
            rows.sort(key=lambda r: r["score"], reverse=True)
            self._rows = rows[:20]
            self.rowcount = len(self._rows)
            return

        if low.startswith("insert into ai_usage"):
            self.store["ai_usage"].append({"params": params})
            self.rowcount = 1
            return

        raise AssertionError(f"Unhandled SQL in Phase 4B test: {low}")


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
    now = int(time.time())
    payload = {
        "email": email,
        "user_id": user_id,
        "role": "candidate",
        "type": "access",
        "iat": now,
        "exp": now + 3600,
    }
    return jwt.encode(payload, Config.SECRET_KEY, algorithm="HS256")


class _MockResponse:
    def __init__(self, status_code: int, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("Invalid JSON")
        return self._payload


@pytest.fixture
def judge_env(monkeypatch):
    judge_mod.clear_language_cache()

    u1_id = str(uuid.uuid4())
    u2_id = str(uuid.uuid4())
    u1 = {"id": u1_id, "name": "Alice Coder", "email": "alice@test.local", "role": "candidate"}
    u2 = {"id": u2_id, "name": "Bob Coder", "email": "bob@test.local", "role": "candidate"}
    store = {
        "users_by_email": {u1["email"]: u1, u2["email"]: u2},
        "users_by_id": {u1_id: u1, u2_id: u2},
        "coding_submissions": [],
        "ai_usage": [],
    }

    monkeypatch.setattr(extensions, "get_db", lambda: _FakeContextManager(store))
    monkeypatch.setattr(coding_routes, "get_db", lambda: _FakeContextManager(store))
    monkeypatch.setattr(auth_helpers, "get_db", lambda: _FakeContextManager(store))
    monkeypatch.setattr(coding_routes, "record_ai_usage", lambda *a, **k: None)

    monkeypatch.setenv("JUDGE0_API_URL", "http://localhost:2358")
    monkeypatch.setattr(Config, "JUDGE0_API_URL", "http://localhost:2358")
    monkeypatch.delenv("JUDGE0_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(Config, "JUDGE0_AUTH_TOKEN", "", raising=False)
    monkeypatch.setattr(Config, "JUDGE0_REQUEST_TIMEOUT", 5)
    monkeypatch.setattr(Config, "JUDGE0_POLL_INTERVAL", 0.0)
    monkeypatch.setattr(Config, "JUDGE0_MAX_POLL_ATTEMPTS", 3)

    # Stub advisory AI feedback cleanly (AI cannot decide pass/fail!)
    def ok_ai(prompt, request_type, validator, **kwargs):
        data = validator({
            "success": False,  # Intentionally opposite to verify Judge0 truth wins!
            "clarity_score": 8,
            "confidence_score": 9,
            "feedback": "Clean solution structure.",
            "suggestions": ["Consider adding type annotations."],
        })
        return AIResult(
            data=data,
            usage=TokenUsage(input_tokens=50, output_tokens=20, total_tokens=70),
            latency_ms=10,
            provider_latency_ms=8,
            retry_delay_ms=0,
            retry_count=0,
            model_used="gemini-test",
            prompt_version="coding_evaluation_v2",
            provider="gemini",
            status="success",
        )

    monkeypatch.setattr(coding_routes.gemini_service, "execute_structured_request", ok_ai)
    monkeypatch.setattr(judge_mod.time, "sleep", lambda _s: None)

    app = Flask(__name__)
    app.register_blueprint(coding_routes.coding_bp, url_prefix="/api/coding")
    app.config["TESTING"] = True

    return {
        "client": app.test_client(),
        "store": store,
        "h1": {"Authorization": f"Bearer {_make_token(u1['email'], u1_id)}"},
        "h2": {"Authorization": f"Bearer {_make_token(u2['email'], u2_id)}"},
    }


def _default_languages():
    return [
        {"id": 71, "name": "Python (3.8.1)"},
        {"id": 63, "name": "JavaScript (Node.js 12.14.0)"},
        {"id": 62, "name": "Java (OpenJDK 13.0.1)"},
        {"id": 54, "name": "C++ (GCC 9.2.0)"},
    ]


def test_public_challenges_strip_hidden_test_cases_and_block_unverified(judge_env, monkeypatch):
    res = judge_env["client"].get("/api/coding/challenges", headers=judge_env["h1"])
    assert res.status_code == 200
    items = res.get_json()
    dsa1 = next(c for c in items if c["id"] == "dsa_1")
    dsa11 = next(c for c in items if c["id"] == "dsa_11")
    assert "test_cases" not in dsa1
    assert dsa1["execution_available"] is True
    assert dsa1["test_case_count"] == 4
    assert dsa11["execution_available"] is False
    assert dsa11["test_case_count"] == 0

    called = []
    monkeypatch.setattr(judge_mod.requests, "get", lambda *a, **k: called.append("get"))
    monkeypatch.setattr(judge_mod.requests, "post", lambda *a, **k: called.append("post"))

    unavail_resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_11", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "submit"},
    )
    assert unavail_resp.status_code == 400
    assert unavail_resp.get_json()["execution_unavailable"] is True
    assert called == []


def test_successful_judge0_polling_and_normalized_output(judge_env, monkeypatch):
    observed = {"posts": [], "polls": [], "headers": []}
    expected_outputs = ["[0,1]\r\n", "[1, 2]\n", "[0, 1]", "[2, 4] "]
    token_seq = iter(["tok-1", "tok-2", "tok-3", "tok-4"])
    poll_state = {}

    def fake_get(url, headers=None, params=None, timeout=None):
        observed["headers"].append(headers)
        if url.endswith("/languages"):
            return _MockResponse(200, _default_languages())
        token = url.rsplit("/", 1)[-1]
        observed["polls"].append((token, params))
        count = poll_state.get(token, 0) + 1
        poll_state[token] = count
        if count == 1:
            return _MockResponse(200, {"status": {"id": 1, "description": "In Queue"}})
        idx = int(token.split("-")[1]) - 1
        return _MockResponse(200, {
            "status": {"id": 3, "description": "Accepted"},
            "stdout": expected_outputs[idx],
            "stderr": None,
            "compile_output": None,
            "time": "0.015",
            "memory": 4200,
        })

    def fake_post(url, headers=None, params=None, json=None, timeout=None):
        observed["posts"].append((url, params, json))
        assert url == "http://localhost:2358/submissions"
        assert params == {"base64_encoded": "false"}
        assert "wait" not in params
        assert "X-RapidAPI-Key" not in (headers or {})
        assert "X-RapidAPI-Host" not in (headers or {})
        assert json["language_id"] == 71
        assert "PrepAI Test Harness" in json["source_code"]
        return _MockResponse(201, {"token": next(token_seq)})

    monkeypatch.setattr(judge_mod.requests, "get", fake_get)
    monkeypatch.setattr(judge_mod.requests, "post", fake_post)

    # 1. action="run" passes all 4 tests, does NOT insert into coding_submissions
    run_resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_1", "code": "def twoSum(nums, target):\n    return [0, 1]", "language": "python", "action": "run"},
    )
    assert run_resp.status_code == 200
    body = run_resp.get_json()
    assert body["success"] is True
    assert body["execution_status"] == "accepted"
    assert body["passed_tests"] == 4
    assert body["total_tests"] == 4
    assert body["compilation_error"] is None
    assert body["runtime_error"] is None
    assert body["timed_out"] is False
    assert body["test_results"][0]["hidden"] is False
    assert body["test_results"][1]["hidden"] is True
    assert "expected_output" not in body["test_results"][1]
    assert len(judge_env["store"]["coding_submissions"]) == 0
    assert len(observed["posts"]) == 4

    # 2. action="submit" twice on same challenge counts leaderboard DISTINCT once (+500 PTS)
    for _ in range(2):
        token_seq = iter(["tok-1", "tok-2", "tok-3", "tok-4"])
        poll_state.clear()
        sub_resp = judge_env["client"].post(
            "/api/coding/submit",
            headers=judge_env["h1"],
            json={"challenge_id": "dsa_1", "code": "def twoSum(nums, target):\n    return [0, 1]", "language": "python", "action": "submit"},
        )
        assert sub_resp.status_code == 200
        assert sub_resp.get_json()["success"] is True

    assert len(judge_env["store"]["coding_submissions"]) == 2
    lb = judge_env["client"].get("/api/coding/leaderboard", headers=judge_env["h1"])
    assert lb.status_code == 200
    assert lb.get_json() == [{"name": "Alice Coder", "challenges_solved": 1, "score": 500}]


def test_wrong_answer_gives_no_leaderboard_reward(judge_env, monkeypatch):
    def fake_get(url, headers=None, params=None, timeout=None):
        if url.endswith("/languages"):
            return _MockResponse(200, _default_languages())
        return _MockResponse(200, {
            "status": {"id": 3, "description": "Accepted"},
            "stdout": "[9, 9]",
            "time": "0.010",
            "memory": 3000,
        })

    monkeypatch.setattr(judge_mod.requests, "get", fake_get)
    monkeypatch.setattr(judge_mod.requests, "post", lambda *a, **k: _MockResponse(201, {"token": "t-wrong"}))

    resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h2"],
        json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [9, 9]", "language": "python", "action": "submit"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is False
    assert body["execution_status"] == "wrong_answer"
    assert body["passed_tests"] == 0
    assert body["total_tests"] == 4

    lb = judge_env["client"].get("/api/coding/leaderboard", headers=judge_env["h2"])
    assert lb.get_json() == []


def test_compilation_error_stops_early_and_returns_details(judge_env, monkeypatch):
    post_count = 0

    def fake_get(url, headers=None, params=None, timeout=None):
        if url.endswith("/languages"):
            return _MockResponse(200, _default_languages())
        return _MockResponse(200, {
            "status": {"id": 6, "description": "Compilation Error"},
            "compile_output": "main.cpp:4:12: error: expected ';' before '}' token",
            "time": "0.000",
            "memory": 0,
        })

    def fake_post(*a, **k):
        nonlocal post_count
        post_count += 1
        return _MockResponse(201, {"token": f"t-ce-{post_count}"})

    monkeypatch.setattr(judge_mod.requests, "get", fake_get)
    monkeypatch.setattr(judge_mod.requests, "post", fake_post)

    resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_1", "code": "int main() { return 0 }", "language": "cpp", "action": "submit"},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["success"] is False
    assert body["execution_status"] == "compilation_error"
    assert "expected ';'" in body["compilation_error"]
    assert post_count == 1  # Compilation errors halt remaining hidden cases
    assert judge_env["client"].get("/api/coding/leaderboard", headers=judge_env["h1"]).get_json() == []


def test_runtime_error_and_time_limit_exceeded(judge_env, monkeypatch):
    # Runtime Error (status_id=11)
    def fake_get_re(url, **k):
        if url.endswith("/languages"):
            return _MockResponse(200, _default_languages())
        return _MockResponse(200, {
            "status": {"id": 11, "description": "Runtime Error (NZEC)"},
            "stderr": "ZeroDivisionError: division by zero",
            "time": "0.011",
            "memory": 3100,
        })

    monkeypatch.setattr(judge_mod.requests, "get", fake_get_re)
    monkeypatch.setattr(judge_mod.requests, "post", lambda *a, **k: _MockResponse(201, {"token": "t-re"}))

    re_resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_8", "code": "def climbStairs(n): return 1 // 0", "language": "python", "action": "run"},
    )
    assert re_resp.status_code == 200
    re_body = re_resp.get_json()
    assert re_body["success"] is False
    assert re_body["execution_status"] == "runtime_error"
    assert "ZeroDivisionError" in re_body["runtime_error"]

    # Time Limit Exceeded (status_id=5)
    def fake_get_tle(url, **k):
        if url.endswith("/languages"):
            return _MockResponse(200, _default_languages())
        return _MockResponse(200, {
            "status": {"id": 5, "description": "Time Limit Exceeded"},
            "time": "2.000",
            "memory": 5120,
        })

    monkeypatch.setattr(judge_mod.requests, "get", fake_get_tle)
    tle_resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_8", "code": "def climbStairs(n):\n    while True: pass", "language": "python", "action": "submit"},
    )
    assert tle_resp.status_code == 200
    tle_body = tle_resp.get_json()
    assert tle_body["success"] is False
    assert tle_body["timed_out"] is True
    assert tle_body["execution_status"] == "time_limit_exceeded"
    assert judge_env["client"].get("/api/coding/leaderboard", headers=judge_env["h1"]).get_json() == []


def test_polling_timeout_returns_504_without_persisting(judge_env, monkeypatch):
    def fake_get(url, **k):
        if url.endswith("/languages"):
            return _MockResponse(200, _default_languages())
        return _MockResponse(200, {"status": {"id": 2, "description": "Processing"}})

    monkeypatch.setattr(judge_mod.requests, "get", fake_get)
    monkeypatch.setattr(judge_mod.requests, "post", lambda *a, **k: _MockResponse(201, {"token": "t-slow"}))

    resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "submit"},
    )
    assert resp.status_code == 504
    assert resp.get_json()["execution_timeout"] is True
    assert len(judge_env["store"]["coding_submissions"]) == 0


def test_judge0_api_unavailable_and_rate_limit_redact_secrets(judge_env, monkeypatch):
    def fake_get_down(url, **k):
        raise requests.RequestException("Internal Docker network timeout on http://judge0-server:2358/languages")

    monkeypatch.setattr(judge_mod.requests, "get", fake_get_down)
    down_resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "submit"},
    )
    assert down_resp.status_code == 503
    down_body = down_resp.get_json()
    assert down_body["sandbox_unavailable"] is True
    assert "judge0-server" not in down_body["error"]
    assert len(judge_env["store"]["coding_submissions"]) == 0

    judge_mod.clear_language_cache()
    monkeypatch.setattr(judge_mod.requests, "get", lambda u, **k: _MockResponse(200, _default_languages()))
    monkeypatch.setattr(judge_mod.requests, "post", lambda *a, **k: _MockResponse(429, {"message": "Too many requests"}))

    rl_resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "submit"},
    )
    assert rl_resp.status_code == 429
    assert rl_resp.get_json()["rate_limited"] is True
    assert len(judge_env["store"]["coding_submissions"]) == 0


def test_invalid_language_and_missing_credentials(judge_env, monkeypatch):
    bad_lang = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_1", "code": "puts 1", "language": "ruby", "action": "submit"},
    )
    assert bad_lang.status_code == 400

    monkeypatch.delenv("JUDGE0_API_URL", raising=False)
    monkeypatch.setattr(Config, "JUDGE0_API_URL", "")
    missing_cfg = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "submit"},
    )
    assert missing_cfg.status_code == 503
    assert missing_cfg.get_json()["sandbox_unavailable"] is True
    assert len(judge_env["store"]["coding_submissions"]) == 0


def test_per_process_limits_mode_adjusts_rlimit_as_for_js_and_java(judge_env, monkeypatch):
    seen_payloads = []
    monkeypatch.setattr(judge_mod.requests, "get", lambda u, **k: _MockResponse(200, _default_languages()))
    monkeypatch.setattr(
        judge_mod.requests,
        "post",
        lambda u, json=None, **k: (seen_payloads.append(json), _MockResponse(201, {"token": "tok"}))[1],
    )

    monkeypatch.setenv("JUDGE0_PER_PROCESS_LIMITS", "false")
    for lang, lid in (("python", 71), ("javascript", 63), ("java", 62), ("cpp", 54)):
        judge_mod.judge0_service.submit_submission("code", lid, "", language=lang)
    assert [p["memory_limit"] for p in seen_payloads] == [128000, 128000, 128000, 128000]
    assert all("enable_per_process_and_thread_memory_limit" not in p for p in seen_payloads)

    seen_payloads.clear()
    monkeypatch.setenv("JUDGE0_PER_PROCESS_LIMITS", "true")
    for lang, lid in (("python", 71), ("javascript", 63), ("java", 62), ("cpp", 54)):
        judge_mod.judge0_service.submit_submission("code", lid, "", language=lang)
    assert [p["memory_limit"] for p in seen_payloads] == [128000, 1024000, 5120000, 128000]
    assert all(p["enable_per_process_and_thread_time_limit"] is True for p in seen_payloads)
    assert all(p["enable_per_process_and_thread_memory_limit"] is True for p in seen_payloads)


def test_judge0_auth_token_header_and_401_403_redaction(judge_env, monkeypatch, caplog):
    seen_get_headers = []
    seen_post_headers = []

    def fake_get(url, headers=None, params=None, timeout=None):
        seen_get_headers.append(dict(headers or {}))
        if url.endswith("/languages"):
            return _MockResponse(200, _default_languages())
        return _MockResponse(200, {
            "status": {"id": 3, "description": "Accepted"},
            "stdout": "[0, 1]\n",
            "stderr": None,
            "compile_output": None,
            "time": "0.01",
            "memory": 3100,
        })

    def fake_post(url, headers=None, params=None, json=None, timeout=None):
        seen_post_headers.append(dict(headers or {}))
        return _MockResponse(201, {"token": "tok-auth-1"})

    monkeypatch.setattr(judge_mod.requests, "get", fake_get)
    monkeypatch.setattr(judge_mod.requests, "post", fake_post)

    # 1. Token absent -> no X-Auth-Token sent (preserves local Docker compatibility)
    res_no_auth = judge_mod.judge0_service.execute_challenge(
        "def twoSum(n, t): return [0, 1]",
        "python",
        {"id": "dsa_1", "function_name": "twoSum", "execution_available": True, "test_cases": [{"input": "[2,7]\n9", "expected_output": "[0, 1]", "is_sample": True}]},
    )
    assert res_no_auth["success"] is True
    assert all("X-Auth-Token" not in h for h in seen_get_headers + seen_post_headers)

    # 2. Token configured -> X-Auth-Token sent on /languages, /submissions POST, and /submissions/{token} GET
    secret_tok = "super_secret_judge0_token_value_987654"
    judge_mod.clear_language_cache()
    seen_get_headers.clear()
    seen_post_headers.clear()
    monkeypatch.setenv("JUDGE0_AUTH_TOKEN", secret_tok)

    res_with_auth = judge_mod.judge0_service.execute_challenge(
        "def twoSum(n, t): return [0, 1]",
        "python",
        {"id": "dsa_1", "function_name": "twoSum", "execution_available": True, "test_cases": [{"input": "[2,7]\n9", "expected_output": "[0, 1]", "is_sample": True}]},
    )
    assert res_with_auth["success"] is True
    assert len(seen_get_headers) >= 2 and len(seen_post_headers) == 1
    assert all(h.get("X-Auth-Token") == secret_tok for h in seen_get_headers + seen_post_headers)

    # 3. HTTP 401 / 403 -> handled safely as 503 sandbox_unavailable without leaking token in body or logs
    for status_code in (401, 403):
        judge_mod.clear_language_cache()
        caplog.clear()
        monkeypatch.setattr(
            judge_mod.requests,
            "get",
            lambda u, **k: _MockResponse(status_code, {"error": f"unauthorized {secret_tok}"}),
        )
        resp = judge_env["client"].post(
            "/api/coding/submit",
            headers=judge_env["h1"],
            json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "submit"},
        )
        assert resp.status_code == 503
        body = resp.get_json()
        assert body["sandbox_unavailable"] is True
        assert secret_tok not in resp.get_data(as_text=True)
        assert secret_tok not in caplog.text
        assert len(judge_env["store"]["coding_submissions"]) == 0

    # 4. Placeholder token rejected before outbound HTTP requests
    judge_mod.clear_language_cache()
    monkeypatch.setenv("JUDGE0_AUTH_TOKEN", "<GENERATE_RANDOM_JUDGE0_AUTH_TOKEN>")
    monkeypatch.setattr(
        judge_mod.requests,
        "get",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("HTTP call must not run for placeholder token")),
    )
    placeholder_resp = judge_env["client"].post(
        "/api/coding/submit",
        headers=judge_env["h1"],
        json={"challenge_id": "dsa_1", "code": "def twoSum(n, t): return [0, 1]", "language": "python", "action": "submit"},
    )
    assert placeholder_resp.status_code == 503
    assert placeholder_resp.get_json()["sandbox_unavailable"] is True
