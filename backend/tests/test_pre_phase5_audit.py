"""
Pre-Phase 5 Production Readiness Audit Regression Tests:
1. DOCX & TXT resume extraction + corrupt ZIP safety
2. Profile update validation, cache invalidation, and resume upload header/size checks
3. Admin activity distinct solved count & timezone-safe sorting
4. Challenge suite structural integrity across all 15 Judge0-enabled challenges (60 cases)
"""
import io
import os
import sys
import uuid
import zipfile
import time
from datetime import datetime, timezone

import jwt
import psycopg2.pool
import pytest
from flask import Flask

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("SECRET_KEY", "test_pre_phase5_audit_secret_32_bytes_min")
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
import routes.admin as admin_routes  # noqa: E402
import routes.profile as profile_routes  # noqa: E402
import utils.auth_helpers as auth_helpers  # noqa: E402
from utils.resume_parser import extract_text_from_file  # noqa: E402
from routes.coding_data import CHALLENGES  # noqa: E402
from app.services.judge_service import prepare_executable_source, outputs_match  # noqa: E402


def _make_docx_bytes(paragraphs):
    buf = io.BytesIO()
    body_xml = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def test_resume_parser_extracts_docx_and_txt_safely(tmp_path):
    docx_file = tmp_path / "resume.docx"
    docx_file.write_bytes(_make_docx_bytes(["Senior Backend Engineer", "Python PostgreSQL Docker"]))
    assert "Senior Backend Engineer" in extract_text_from_file(str(docx_file))
    assert "Python PostgreSQL Docker" in extract_text_from_file(str(docx_file))

    txt_file = tmp_path / "resume.txt"
    txt_file.write_text("Full Stack Engineer\nReact Node.js AWS", encoding="utf-8")
    assert "React Node.js AWS" in extract_text_from_file(str(txt_file))

    corrupt_docx = tmp_path / "corrupt.docx"
    corrupt_docx.write_bytes(b"not-a-zip-archive")
    assert extract_text_from_file(str(corrupt_docx)) == ""


def test_profile_update_and_resume_validation(monkeypatch):
    uid = str(uuid.uuid4())
    user_rec = {"id": uid, "name": "Jane Doe", "email": "jane@test.local", "role": "candidate"}
    updated_payloads = []
    invalidated_ids = []

    monkeypatch.setattr(auth_helpers, "_get_user_by_email", lambda _e: dict(user_rec))
    monkeypatch.setattr(profile_routes, "update_user_fields", lambda u, fields: updated_payloads.append((u, fields)))
    monkeypatch.setattr(profile_routes, "invalidate_user_cache", lambda u: invalidated_ids.append(u))

    token = jwt.encode(
        {"email": user_rec["email"], "type": "access", "exp": int(time.time()) + 3600},
        Config.get_secret_key(),
        algorithm="HS256",
    )
    headers = {"Authorization": f"Bearer {token}"}

    app = Flask(__name__)
    app.register_blueprint(profile_routes.profile_bp, url_prefix="/api/profile")
    client = app.test_client()

    # Malformed JSON returns 400 (never 500)
    bad_json = client.put("/api/profile/update", headers=headers, data="{bad json", content_type="application/json")
    assert bad_json.status_code == 400

    # Valid target_job updates, role escalation ignored, cache invalidated
    ok_upd = client.put(
        "/api/profile/update",
        headers=headers,
        json={"target_job": "Staff Platform Engineer", "role": "admin"},
    )
    assert ok_upd.status_code == 200
    assert updated_payloads[-1][1] == {"target_job": "Staff Platform Engineer"}
    assert uid in invalidated_ids

    # Invalid .docx header rejected cleanly
    bad_docx = client.post(
        "/api/profile/resume/upload",
        headers=headers,
        data={"resume": (io.BytesIO(b"FAKE_NOT_ZIP"), "cv.docx")},
        content_type="multipart/form-data",
    )
    assert bad_docx.status_code == 400

    # Valid .docx accepted & parsed
    good_docx = client.post(
        "/api/profile/resume/upload",
        headers=headers,
        data={"resume": (io.BytesIO(_make_docx_bytes(["Platform Engineer Kubernetes Python"])), "cv.docx")},
        content_type="multipart/form-data",
    )
    assert good_docx.status_code == 200
    assert "Kubernetes" in good_docx.get_json()["extracted_text"]


def test_admin_activity_distinct_coding_and_tz_safe_sorting(monkeypatch):
    admin_id = str(uuid.uuid4())
    cand_id = str(uuid.uuid4())
    admin_user = {"id": admin_id, "name": "Admin", "email": "admin@test.local", "role": "admin"}
    cand_user = {
        "id": cand_id,
        "name": "Candidate",
        "email": "cand@test.local",
        "role": "candidate",
        "onboarding_completed": True,
        "is_verified": True,
        "resume_filename": None,
        "resume_updated_at": None,
    }

    class _AdminCur:
        def __init__(self):
            self._rows = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return list(self._rows)

        def execute(self, sql, params=None):
            low = " ".join(sql.split()).lower()
            if "from users where id = %s" in low:
                self._rows = [cand_user]
            elif "from interviews where user_id = %s" in low:
                self._rows = [
                    {"id": str(uuid.uuid4()), "role": "Backend", "difficulty": "Medium", "overall_score": 80, "created_at": datetime.now(timezone.utc)},
                    {"id": str(uuid.uuid4()), "role": "Systems", "difficulty": "Hard", "overall_score": 70, "created_at": None},
                ]
            elif "from coding_submissions where user_id = %s" in low:
                self._rows = [
                    {"id": "1", "challenge_id": "dsa_1", "success": True, "created_at": datetime.now(timezone.utc)},
                    {"id": "2", "challenge_id": "dsa_1", "success": True, "created_at": datetime.now(timezone.utc)},
                    {"id": "3", "challenge_id": "dsa_3", "success": False, "created_at": datetime.now(timezone.utc)},
                ]

    class _AdminConn:
        closed = 0

        def cursor(self, cursor_factory=None):
            return _AdminCur()

    class _Ctx:
        def __enter__(self):
            return _AdminConn()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(auth_helpers, "_get_user_by_email", lambda _e: dict(admin_user))
    monkeypatch.setattr(admin_routes, "get_db", lambda: _Ctx())

    token = jwt.encode(
        {"email": admin_user["email"], "type": "access", "exp": int(time.time()) + 3600},
        Config.get_secret_key(),
        algorithm="HS256",
    )

    app = Flask(__name__)
    app.register_blueprint(admin_routes.admin_bp, url_prefix="/api/admin")
    client = app.test_client()

    resp = client.get(f"/api/admin/user/{cand_id}/activity", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    stats = resp.get_json()["stats"]
    assert stats["coding_challenges_submitted"] == 3
    assert stats["coding_challenges_solved"] == 1  # Distinct dsa_1 only


def test_all_verified_challenges_match_harness_and_reference_solutions():
    reference_py = {
        "dsa_1": "def twoSum(nums, target):\n    seen = {}\n    for i, n in enumerate(nums):\n        if target - n in seen:\n            return [seen[target - n], i]\n        seen[n] = i",
        "dsa_3": "def isPalindrome(s):\n    c = [x.lower() for x in s if x.isalnum()]\n    return c == c[::-1]",
        "dsa_4": "def isAnagram(s, t):\n    return sorted(s) == sorted(t)",
        "dsa_5": "def containsDuplicate(nums):\n    return len(nums) != len(set(nums))",
        "dsa_6": "def maxSubArray(nums):\n    b = c = nums[0]\n    for x in nums[1:]:\n        c = max(x, c + x)\n        b = max(b, c)\n    return b",
        "dsa_8": "def climbStairs(n):\n    a, b = 1, 1\n    for _ in range(n - 1):\n        a, b = b, a + b\n    return b",
        "dsa_9": "def missingNumber(nums):\n    n = len(nums)\n    return n * (n + 1) // 2 - sum(nums)",
        "dsa_10": "def search(nums, target):\n    l, r = 0, len(nums) - 1\n    while l <= r:\n        m = (l + r) // 2\n        if nums[m] == target:\n            return m\n        if nums[m] < target:\n            l = m + 1\n        else:\n            r = m - 1\n    return -1",
        "dsa_22": "def lengthOfLongestSubstring(s):\n    seen, st, b = {}, 0, 0\n    for i, c in enumerate(s):\n        if c in seen and seen[c] >= st:\n            st = seen[c] + 1\n        seen[c] = i\n        b = max(b, i - st + 1)\n    return b",
        "dsa_23": "def maxArea(height):\n    l, r, b = 0, len(height) - 1, 0\n    while l < r:\n        b = max(b, min(height[l], height[r]) * (r - l))\n        if height[l] < height[r]:\n            l += 1\n        else:\n            r -= 1\n    return b",
        "dsa_27": "def coinChange(coins, amount):\n    dp = [amount + 1] * (amount + 1)\n    dp[0] = 0\n    for a in range(1, amount + 1):\n        for c in coins:\n            if c <= a:\n                dp[a] = min(dp[a], dp[a - c] + 1)\n    return dp[amount] if dp[amount] <= amount else -1",
        "dsa_28": "from bisect import bisect_left\ndef lengthOfLIS(nums):\n    t = []\n    for x in nums:\n        i = bisect_left(t, x)\n        if i == len(t):\n            t.append(x)\n        else:\n            t[i] = x\n    return len(t)",
        "dsa_43": "def trap(height):\n    if not height:\n        return 0\n    l, r, lm, rm, w = 0, len(height) - 1, height[0], height[-1], 0\n    while l < r:\n        if lm <= rm:\n            l += 1\n            lm = max(lm, height[l])\n            w += lm - height[l]\n        else:\n            r -= 1\n            rm = max(rm, height[r])\n            w += rm - height[r]\n    return w",
        "dsa_47": "def longestValidParentheses(s):\n    st, b = [-1], 0\n    for i, c in enumerate(s):\n        if c == '(':\n            st.append(i)\n        else:\n            st.pop()\n            if not st:\n                st.append(i)\n            else:\n                b = max(b, i - st[-1])\n    return b",
        "dsa_48": "def minDistance(w1, w2):\n    m, n = len(w1), len(w2)\n    dp = list(range(n + 1))\n    for i in range(1, m + 1):\n        prev, dp[0] = dp[0], i\n        for j in range(1, n + 1):\n            cur = dp[j]\n            dp[j] = prev if w1[i - 1] == w2[j - 1] else 1 + min(prev, dp[j], dp[j - 1])\n            prev = cur\n    return dp[n]",
    }

    verified = [c for c in CHALLENGES if c.get("execution_available")]
    assert len(verified) == 15

    import io as _io
    from contextlib import redirect_stdout
    for ch in verified:
        cid = ch["id"]
        fn = ch["function_name"]
        assert f"def {fn}(" in ch["starter_code"]
        assert len(ch["test_cases"]) >= 4
        assert sum(1 for tc in ch["test_cases"] if tc.get("is_sample")) == 1
        src = prepare_executable_source(reference_py[cid], "python", ch)
        compiled = compile(src, f"<{cid}>", "exec")
        for tc in ch["test_cases"]:
            buf = _io.StringIO()
            old_stdin = sys.stdin
            try:
                sys.stdin = _io.StringIO(tc["input"])
                with redirect_stdout(buf):
                    exec(compiled, {"__name__": "__main__"})
            finally:
                sys.stdin = old_stdin
            assert outputs_match(buf.getvalue(), tc["expected_output"]), (cid, tc, buf.getvalue())


def test_gunicorn_single_worker_default_and_multiworker_guard(monkeypatch):
    import importlib.util

    conf_path = os.path.join(BACKEND_DIR, "gunicorn.conf.py")

    def _load_gunicorn():
        spec = importlib.util.spec_from_file_location("test_gunicorn_conf", conf_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    monkeypatch.delenv("GUNICORN_WORKERS", raising=False)
    monkeypatch.delenv("GUNICORN_THREADS", raising=False)
    monkeypatch.delenv("RATE_LIMIT_BACKEND", raising=False)
    mod = _load_gunicorn()
    assert mod.workers == 1
    assert mod.worker_class == "gthread"
    assert mod.threads == 8

    # Multiple workers without Redis must fail loudly in both gunicorn.conf.py and Config.validate()
    monkeypatch.setenv("GUNICORN_WORKERS", "2")
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "memory")
    with pytest.raises(RuntimeError, match="RATE_LIMIT_BACKEND=redis"):
        _load_gunicorn()

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SECRET_KEY", "a_very_secure_production_secret_key_over_32_bytes")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@db.neon.tech/app?sslmode=require")
    with pytest.raises(RuntimeError, match="RATE_LIMIT_BACKEND=redis"):
        Config.validate()


def test_recordings_disabled_flag_blocks_uploads_without_breaking_interviews(monkeypatch):
    import routes.interview as interview_routes

    uid = str(uuid.uuid4())
    sid = str(uuid.uuid4())
    user_rec = {"id": uid, "name": "Rec Disabled", "email": "rec_off@test.local", "role": "candidate"}

    class _RecCur:
        def __init__(self):
            self._rows = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def execute(self, sql, params=None):
            low = " ".join(sql.split()).lower()
            if "from interviews" in low:
                self._rows = [{
                    "id": sid,
                    "user_id": uid,
                    "role": "Backend",
                    "status": "active",
                    "questions": [{"id": 1, "question": "Explain HTTP"}],
                    "answers": [],
                    "interview_state": {},
                    "strategy": {"total_questions": 5},
                    "recording_url": "",
                }]
            elif "update interviews" in low:
                self._rows = []

    class _RecConn:
        closed = 0

        def cursor(self, cursor_factory=None):
            return _RecCur()

    class _RecCtx:
        def __enter__(self):
            return _RecConn()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(auth_helpers, "_get_user_by_email", lambda _e: dict(user_rec))
    monkeypatch.setattr(interview_routes, "get_db", lambda: _RecCtx())
    monkeypatch.setattr(interview_routes, "_maybe_cleanup_expired_recordings", lambda: None)

    # Defaults: False in production unless opted in, True in dev
    monkeypatch.delenv("RECORDINGS_ENABLED", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert Config.is_recordings_enabled() is False
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert Config.is_recordings_enabled() is True

    # Explicit disable via env var
    monkeypatch.setenv("RECORDINGS_ENABLED", "false")

    token = jwt.encode(
        {"email": user_rec["email"], "type": "access", "exp": int(time.time()) + 3600},
        Config.get_secret_key(),
        algorithm="HS256",
    )
    headers = {"Authorization": f"Bearer {token}"}

    app = Flask(__name__)
    app.register_blueprint(interview_routes.interview_bp, url_prefix="/api/interview")
    client = app.test_client()

    cfg_res = client.get("/api/interview/recording-config", headers=headers)
    assert cfg_res.status_code == 200
    assert cfg_res.get_json()["recordings_enabled"] is False

    # Opt-in consent True fails cleanly with 403 when disabled; opt-out consent False succeeds cleanly
    consent_yes = client.post(
        f"/api/interview/session/{sid}/recording-consent",
        headers=headers,
        json={"consent": True},
    )
    assert consent_yes.status_code == 403
    assert consent_yes.get_json()["recordings_enabled"] is False

    consent_no = client.post(
        f"/api/interview/session/{sid}/recording-consent",
        headers=headers,
        json={"consent": False},
    )
    assert consent_no.status_code == 200

    # Upload blocked cleanly with 403
    upload_res = client.post(
        "/api/interview/upload-recording",
        headers=headers,
        data={"session_id": sid, "consent": "true", "recording": (io.BytesIO(b"\x1a\x45\xdf\xa3data"), "clip.webm")},
        content_type="multipart/form-data",
    )
    assert upload_res.status_code == 403
    assert upload_res.get_json()["recordings_enabled"] is False

    # Interview session retrieval still works normally
    sess_res = client.get(f"/api/interview/session/{sid}", headers=headers)
    assert sess_res.status_code == 200
    assert sess_res.get_json()["recordings_enabled"] is False


def test_phase57_single_instance_compose_nginx_and_oauth_docker_build():
    repo_root = os.path.abspath(os.path.join(BACKEND_DIR, ".."))
    compose_txt = open(os.path.join(repo_root, "docker-compose.yml"), encoding="utf-8").read()
    nginx_txt = open(os.path.join(repo_root, "nginx", "nginx.conf"), encoding="utf-8").read()
    fe_dockerfile = open(os.path.join(repo_root, "frontend", "Dockerfile"), encoding="utf-8").read()
    fe_dockerignore = open(os.path.join(repo_root, "frontend", ".dockerignore"), encoding="utf-8").read()

    # Single backend container only (Redis-free initial deployment)
    assert "backend_1:" in compose_txt
    assert "backend_2" not in compose_txt
    assert "backend_3" not in compose_txt
    assert "GUNICORN_WORKERS=1" in compose_txt
    assert "RATE_LIMIT_BACKEND=memory" in compose_txt
    assert "VITE_GOOGLE_CLIENT_ID" in compose_txt

    # Nginx aligned to single backend_1 and Flask 52MB max body limit
    assert "server backend_1:5000" in nginx_txt
    assert "backend_2" not in nginx_txt
    assert "backend_3" not in nginx_txt
    assert "client_max_body_size 52M;" in nginx_txt

    # Frontend Dockerfile accepts only public Vite build args while .env remains ignored
    assert "ARG VITE_GOOGLE_CLIENT_ID" in fe_dockerfile
    assert "ARG VITE_API_URL" in fe_dockerfile
    assert "SECRET_KEY" not in fe_dockerfile
    assert "DATABASE_URL" not in fe_dockerfile
    assert ".env" in fe_dockerignore
