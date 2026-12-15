import importlib
import logging
import os
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import jwt
import pytest
from werkzeug.security import generate_password_hash

# Ensure backend/ is importable
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


class _FakeCursor:
    def __init__(self, store):
        self.store = store
        self._one = None
        self._many = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        q = " ".join(str(query).split()).lower()
        params = params or ()
        self._one = None
        self._many = []

        if q.startswith("select 1"):
            self._one = (1,)
            return

        if "from users where email = %s" in q:
            target = str(params[0])
            if "lower(trim(email))" in q:
                clean = target.strip().lower()
                matches = [u for u in self.store["users"].values() if str(u.get("email", "")).strip().lower() == clean]
                matches.sort(key=lambda u: 0 if str(u.get("role") or "").strip().lower() == "admin" else 1)
                self._one = matches[0] if matches else None
            else:
                self._one = self.store["users"].get(target)
            return

        if "from users where id = %s" in q:
            uid = str(params[0])
            for u in self.store["users"].values():
                if str(u["id"]) == uid:
                    self._one = u
                    return
            self._one = None
            return

        if q.startswith("insert into users"):
            name, email, pw_hash = params[0], str(params[1]).strip().lower(), params[2]
            uid = str(uuid.uuid4())
            user = {
                "id": uid,
                "name": name,
                "email": email,
                "password_hash": pw_hash,
                "role": "candidate",
                "is_verified": True,
                "email_verified": True,
                "onboarding_completed": False,
                "education": "",
                "current_job": "",
                "target_job": "",
                "bio": "",
                "resume_filename": None,
                "resume_updated_at": None,
                "created_at": datetime.now(timezone.utc),
            }
            self.store["users"][email] = user
            self._one = {
                "id": uid,
                "name": name,
                "email": email,
                "role": "candidate",
                "is_verified": True,
                "email_verified": True,
                "onboarding_completed": False,
            }
            return

        if q.startswith("update users set is_verified = true"):
            email = str(params[0]).strip().lower()
            if email in self.store["users"]:
                self.store["users"][email]["is_verified"] = True
                self.store["users"][email]["email_verified"] = True
            return

        if q.startswith("update users set password_hash = %s where email = %s"):
            new_hash, email = params[0], str(params[1]).strip().lower()
            if email in self.store["users"]:
                self.store["users"][email]["password_hash"] = new_hash
            return

        if "select count(*) as total from users" in q:
            total = sum(1 for u in self.store["users"].values() if u.get("role") != "admin")
            self._one = {"total": total}
            return

        if "group by to_char(created_at" in q:
            self._many = []
            return

        if "from users u left join interviews" in q:
            self._many = []
            return

        if "from interviews where user_id = %s" in q:
            self._many = []
            return

        if "from coding_submissions where user_id = %s" in q:
            self._many = []
            return

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._many


class _FakeConn:
    closed = 0

    def __init__(self, store):
        self.store = store

    def cursor(self, cursor_factory=None):
        return _FakeCursor(self.store)

    def commit(self):
        pass

    def rollback(self):
        pass


@pytest.fixture
def app_ctx(monkeypatch):
    """Provides an isolated Flask app + test client + in-memory user store."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("SECRET_KEY", "test_secret_key_for_phase1_security_at_least_32_bytes")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-google-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("TRUST_PROXY_COUNT", "0")
    monkeypatch.setenv("AUTH_RATE_LIMIT_CAPACITY", "100")
    monkeypatch.setenv("AUTH_RATE_LIMIT_REFILL_RATE", "100")

    store = {"users": {}}

    # Seed candidate and admin users
    cand_id = str(uuid.uuid4())
    admin_id = str(uuid.uuid4())
    store["users"]["candidate@example.com"] = {
        "id": cand_id,
        "name": "Candidate User",
        "email": "candidate@example.com",
        "password_hash": generate_password_hash("CandidatePass123"),
        "role": "candidate",
        "is_verified": True,
        "email_verified": True,
        "onboarding_completed": True,
        "education": "",
        "current_job": "",
        "target_job": "",
        "bio": "",
        "created_at": datetime.now(timezone.utc),
    }
    store["users"]["admin.user@example.com"] = {
        "id": admin_id,
        "name": "Admin User",
        "email": "admin.user@example.com",
        "password_hash": generate_password_hash("AdminPass123!"),
        "role": "admin",
        "is_verified": True,
        "email_verified": True,
        "onboarding_completed": True,
        "education": "",
        "current_job": "",
        "target_job": "",
        "bio": "",
        "created_at": datetime.now(timezone.utc),
    }

    fake_pool = MagicMock()
    fake_pool.getconn.side_effect = lambda: _FakeConn(store)
    fake_pool.putconn.return_value = None

    with patch("psycopg2.pool.ThreadedConnectionPool", return_value=fake_pool):
        import config
        importlib.reload(config)
        import extensions
        importlib.reload(extensions)

        @contextmanager
        def fake_get_db():
            yield _FakeConn(store)

        monkeypatch.setattr(extensions, "get_db", fake_get_db)
        monkeypatch.setattr(extensions, "init_db", lambda: None)

        import utils.rate_limiter as rl
        importlib.reload(rl)
        import utils.middleware as mw
        importlib.reload(mw)
        import utils.auth_helpers as ah
        importlib.reload(ah)
        monkeypatch.setattr(ah, "get_db", fake_get_db)

        import models.user_model as um
        importlib.reload(um)
        monkeypatch.setattr(um, "get_db", fake_get_db)

        import routes.auth as auth_mod
        importlib.reload(auth_mod)
        import routes.admin as admin_mod
        importlib.reload(admin_mod)
        monkeypatch.setattr(admin_mod, "get_db", fake_get_db)

        import main as main_mod
        monkeypatch.setattr(main_mod, "init_db", lambda: None, raising=False)
        importlib.reload(main_mod)

        app = main_mod.create_app()
        yield {
            "app": app,
            "client": app.test_client(),
            "store": store,
            "config": config,
            "main": main_mod,
            "auth_mod": auth_mod,
            "middleware": mw,
            "rate_limiter": rl,
            "candidate_id": cand_id,
            "admin_id": admin_id,
        }


def _make_jwt(secret, email, token_type="access", include_type=True, exp_delta=timedelta(hours=1), include_exp=True, extra=None):
    payload = {"email": email}
    if include_type:
        payload["type"] = token_type
    if include_exp:
        payload["exp"] = datetime.now(timezone.utc) + exp_delta
    if extra:
        payload.update(extra)
    return jwt.encode(payload, secret, algorithm="HS256")


# =====================================================================
# TASK 1: GOOGLE OAUTH VERIFICATION & IMPERSONATION PREVENTION
# =====================================================================

def test_google_oauth_valid_id_token_creates_or_links_candidate(app_ctx, monkeypatch):
    client = app_ctx["client"]
    verified_claims = {
        "iss": "https://accounts.google.com",
        "aud": "test-google-client-id.apps.googleusercontent.com",
        "sub": "google-sub-12345",
        "email": "new.google.user@gmail.com",
        "email_verified": True,
        "name": "Google Candidate",
    }

    with patch("routes.auth.id_token.verify_oauth2_token", return_value=verified_claims) as mock_verify:
        resp = client.post("/api/auth/google", json={"credential": "valid.google.id.token"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["user"]["email"] == "new.google.user@gmail.com"
        assert body["user"]["role"] == "candidate"
        assert "token" in body
        mock_verify.assert_called_once()
        # Verify audience was explicitly enforced
        assert mock_verify.call_args.kwargs["audience"] == "test-google-client-id.apps.googleusercontent.com"


def test_google_oauth_rejects_missing_or_unverified_legacy_payload(app_ctx):
    client = app_ctx["client"]
    # Attacker tries the old vulnerable payload without a Google ID token
    resp = client.post(
        "/api/auth/google",
        json={"email": "admin.user@example.com", "name": "Admin", "google_id": "fake_id"},
    )
    assert resp.status_code == 400
    assert "token" in resp.get_json()["error"].lower()


def test_google_oauth_rejects_invalid_token(app_ctx):
    client = app_ctx["client"]
    with patch("routes.auth.id_token.verify_oauth2_token", side_effect=ValueError("Invalid signature")):
        resp = client.post("/api/auth/google", json={"credential": "tampered.token"})
        assert resp.status_code == 401


def test_google_oauth_rejects_expired_token(app_ctx):
    client = app_ctx["client"]
    with patch("routes.auth.id_token.verify_oauth2_token", side_effect=ValueError("Token expired")):
        resp = client.post("/api/auth/google", json={"credential": "expired.token"})
        assert resp.status_code == 401


def test_google_oauth_rejects_wrong_audience(app_ctx):
    client = app_ctx["client"]
    with patch("routes.auth.id_token.verify_oauth2_token", side_effect=ValueError("Token has wrong audience")):
        resp = client.post("/api/auth/google", json={"credential": "wrong.aud.token"})
        assert resp.status_code == 401


def test_google_oauth_rejects_wrong_issuer_and_unverified_email(app_ctx):
    client = app_ctx["client"]
    bad_iss = {
        "iss": "https://evil.example.com",
        "aud": "test-google-client-id.apps.googleusercontent.com",
        "sub": "123",
        "email": "attacker@gmail.com",
        "email_verified": True,
    }
    with patch("routes.auth.id_token.verify_oauth2_token", return_value=bad_iss):
        resp = client.post("/api/auth/google", json={"credential": "bad.iss.token"})
        assert resp.status_code == 401

    unverified = {
        "iss": "https://accounts.google.com",
        "aud": "test-google-client-id.apps.googleusercontent.com",
        "sub": "123",
        "email": "candidate@example.com",
        "email_verified": False,
    }
    with patch("routes.auth.id_token.verify_oauth2_token", return_value=unverified):
        resp = client.post("/api/auth/google", json={"credential": "unverified.token"})
        assert resp.status_code == 401


def test_google_oauth_ignores_untrusted_client_email_and_blocks_admin_impersonation(app_ctx):
    client = app_ctx["client"]
    # 1. Client supplies victim's email in body alongside attacker's verified token -> backend uses verified claim only
    attacker_claims = {
        "iss": "accounts.google.com",
        "aud": "test-google-client-id.apps.googleusercontent.com",
        "sub": "attacker-sub",
        "email": "attacker@gmail.com",
        "email_verified": True,
        "name": "Attacker",
    }
    with patch("routes.auth.id_token.verify_oauth2_token", return_value=attacker_claims):
        resp = client.post(
            "/api/auth/google",
            json={
                "credential": "attacker.valid.token",
                "email": "candidate@example.com",
                "role": "admin",
            },
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["user"]["email"] == "attacker@gmail.com"
        assert body["user"]["role"] == "candidate"

    # 2. Even a verified Google token matching an admin's email must NOT grant admin login via OAuth alone
    admin_email_claims = {
        "iss": "https://accounts.google.com",
        "aud": "test-google-client-id.apps.googleusercontent.com",
        "sub": "admin-sub",
        "email": "admin.user@example.com",
        "email_verified": True,
        "name": "Admin User",
    }
    with patch("routes.auth.id_token.verify_oauth2_token", return_value=admin_email_claims):
        resp = client.post("/api/auth/google", json={"credential": "admin.email.token"})
        assert resp.status_code == 403


# =====================================================================
# TASK 2: PRODUCTION SECRETS & DEBUG MODE
# =====================================================================

def test_production_requires_secure_secret_key(monkeypatch):
    import config

    # Missing SECRET_KEY in production must fail
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        importlib.reload(config)

    # Dev fallback secret in production must fail
    monkeypatch.setenv("SECRET_KEY", "prepai_local_dev_secret_key_2026_minimum_32_bytes_long")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        importlib.reload(config)

    # Placeholder SECRET_KEY in production must fail
    monkeypatch.setenv("SECRET_KEY", "<GENERATE_A_SECURE_PRODUCTION_SECRET_MIN_32_BYTES>")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        importlib.reload(config)

    # Too short secret in production must fail
    monkeypatch.setenv("SECRET_KEY", "short_secret")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        importlib.reload(config)

    # Missing DATABASE_URL in production must fail Config.validate()
    monkeypatch.setenv("SECRET_KEY", "a_very_secure_random_production_secret_key_64_chars_long_123456")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    importlib.reload(config)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        config.Config.validate()

    # Valid production secret + DATABASE_URL succeeds
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db")
    importlib.reload(config)
    config.Config.validate()
    assert config.Config.is_production() is True
    assert config.Config.get_secret_key() == "a_very_secure_random_production_secret_key_64_chars_long_123456"

    # Restore dev env for subsequent tests
    monkeypatch.setenv("ENVIRONMENT", "development")
    importlib.reload(config)


def test_production_disables_debug_mode_even_if_flask_debug_set(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SECRET_KEY", "a_very_secure_random_production_secret_key_64_chars_long_123456")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db")
    monkeypatch.setenv("FRONTEND_URL", "https://prepai.example.com")
    monkeypatch.setenv("FLASK_DEBUG", "true")

    fake_pool = MagicMock()
    with patch("psycopg2.pool.ThreadedConnectionPool", return_value=fake_pool):
        import config
        importlib.reload(config)
        import extensions
        importlib.reload(extensions)
        monkeypatch.setattr(extensions, "init_db", lambda: None)
        import main as main_mod
        importlib.reload(main_mod)
        app = main_mod.create_app()
        assert app.config["DEBUG"] is False

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("FLASK_DEBUG", raising=False)
    importlib.reload(config)


# =====================================================================
# TASK 3: JWT TOKEN TYPE VALIDATION, ADMIN, METRICS, RESET REUSE
# =====================================================================

def test_jwt_token_type_validation_rejects_missing_and_non_access_tokens(app_ctx):
    client = app_ctx["client"]
    secret = app_ctx["config"].Config.get_secret_key()

    bad_tokens = [
        _make_jwt(secret, "candidate@example.com", include_type=False),
        _make_jwt(secret, "candidate@example.com", token_type=None),
        _make_jwt(secret, "candidate@example.com", token_type="reset"),
        _make_jwt(secret, "candidate@example.com", token_type="verify"),
        _make_jwt(secret, "candidate@example.com", token_type="refresh"),
        _make_jwt(secret, "candidate@example.com", token_type="access", include_exp=False),
        _make_jwt(secret, "candidate@example.com", token_type="access", exp_delta=timedelta(minutes=-5)),
    ]

    for tok in bad_tokens:
        headers = {"Authorization": f"Bearer {tok}"}
        assert client.get("/api/auth/me", headers=headers).status_code == 401
        assert client.get("/api/dashboard/", headers=headers).status_code == 401
        assert client.get("/api/interview/history", headers=headers).status_code == 401
        assert client.get("/api/profile/resume/get", headers=headers).status_code == 401
        assert client.get("/api/coding/challenges", headers=headers).status_code == 401

    # Invalid Authorization header formats must be rejected (including raw JWT without Bearer)
    good_tok = _make_jwt(secret, "candidate@example.com", token_type="access")
    for bad_header in (
        "",
        good_tok,
        f"bearer {good_tok}",
        f"Bearer  {good_tok}",
        f"Bearer {good_tok} extra",
        "Bearer",
        "Bearer   ",
        "Basic dXNlcjpwYXNz",
        "Token abc123",
        "Bearer not.a.jwt",
    ):
        headers = {"Authorization": bad_header} if bad_header else {}
        assert client.get("/api/auth/me", headers=headers).status_code == 401
        assert client.get("/api/dashboard/", headers=headers).status_code == 401

    # WebSocket token decoder also rejects reset/missing-type tokens
    from utils.auth_helpers import decode_access_token
    reset_tok = _make_jwt(secret, "candidate@example.com", token_type="reset")
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(reset_tok)

    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {good_tok}"}).status_code == 200
    assert client.get("/api/dashboard/", headers={"Authorization": f"Bearer {good_tok}"}).status_code == 200


def test_admin_and_metrics_endpoints_require_admin_role(app_ctx):
    client = app_ctx["client"]
    secret = app_ctx["config"].Config.get_secret_key()
    cand_tok = _make_jwt(secret, "candidate@example.com", token_type="access")
    admin_tok = _make_jwt(secret, "admin.user@example.com", token_type="access")

    admin_endpoints = [
        "/api/admin/analytics",
        "/api/admin/users",
        f"/api/admin/user/{app_ctx['candidate_id']}/activity",
        "/api/metrics",
        "/api/lb-test",
        "/lb-test",
    ]

    for ep in admin_endpoints:
        assert client.get(ep).status_code == 401
        assert client.get(ep, headers={"Authorization": f"Bearer {cand_tok}"}).status_code == 403
        assert client.get(ep, headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 200

    # Invalid UUID returns 400 cleanly, not 500
    bad_uuid_resp = client.get(
        "/api/admin/user/undefined/activity",
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert bad_uuid_resp.status_code == 400


def test_password_reset_token_cannot_be_reused(app_ctx):
    client = app_ctx["client"]

    # Capture token passed to send_password_reset_email without actually sending email
    captured = {}
    with patch("routes.auth.send_password_reset_email", side_effect=lambda email, tok: captured.setdefault("token", tok)):
        resp = client.post("/api/auth/forgot-password", json={"email": "candidate@example.com"})
        assert resp.status_code == 200

    reset_tok = captured["token"]

    # First reset succeeds
    resp1 = client.post(
        "/api/auth/reset-password",
        json={"token": reset_tok, "password": "NewStrongPassword1"},
    )
    assert resp1.status_code == 200

    # Reuse of the exact same token must fail
    resp2 = client.post(
        "/api/auth/reset-password",
        json={"token": reset_tok, "password": "AnotherPassword2"},
    )
    assert resp2.status_code == 400
    assert "already been used" in resp2.get_json()["error"].lower()

    # Old password fails, new password succeeds
    assert client.post("/api/auth/login", json={"email": "candidate@example.com", "password": "CandidatePass123"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "candidate@example.com", "password": "NewStrongPassword1"}).status_code == 200


# =====================================================================
# TASK 4: CORS RESTRICTIONS & STRICT AUTH RATE LIMITING
# =====================================================================

def test_production_cors_rejects_localhost_and_allows_configured_origin(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SECRET_KEY", "a_very_secure_random_production_secret_key_64_chars_long_123456")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db")
    monkeypatch.setenv("FRONTEND_URL", "https://app.prepai.example.com")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://[::1]:5173,http://[::1]")

    fake_pool = MagicMock()
    with patch("psycopg2.pool.ThreadedConnectionPool", return_value=fake_pool):
        import config
        importlib.reload(config)
        import extensions
        importlib.reload(extensions)
        monkeypatch.setattr(extensions, "init_db", lambda: None)
        import main as main_mod
        importlib.reload(main_mod)
        app = main_mod.create_app()
        client = app.test_client()

        assert main_mod.get_allowed_origins() == ["https://app.prepai.example.com"]

        # Localhost (IPv4 + IPv6) and untrusted origins must never receive Access-Control-Allow-Origin in production
        for bad_origin in (
            "http://localhost",
            "http://localhost:5173",
            "http://127.0.0.1",
            "http://[::1]",
            "http://[::1]:5173",
            "https://evil.com",
        ):
            opt = client.options("/api/auth/login", headers={"Origin": bad_origin})
            assert "Access-Control-Allow-Origin" not in opt.headers
            get_resp = client.get("/api/health", headers={"Origin": bad_origin})
            assert "Access-Control-Allow-Origin" not in get_resp.headers
            opt_catchall = client.options("/api/nonexistent-preflight", headers={"Origin": bad_origin})
            assert opt_catchall.status_code == 403
            assert "Access-Control-Allow-Origin" not in opt_catchall.headers

        # Configured production frontend allowed
        good_opt = client.options("/api/auth/login", headers={"Origin": "https://app.prepai.example.com"})
        assert good_opt.status_code == 200
        assert good_opt.headers.get("Access-Control-Allow-Origin") == "https://app.prepai.example.com"

        # Baseline security headers present
        health = client.get("/api/health", headers={"Origin": "https://app.prepai.example.com"})
        assert health.headers.get("X-Content-Type-Options") == "nosniff"
        assert health.headers.get("X-Frame-Options") == "SAMEORIGIN"

    monkeypatch.setenv("ENVIRONMENT", "development")
    importlib.reload(config)


def test_auth_rate_limiting_and_untrusted_xff_protection(app_ctx, monkeypatch):
    mw = app_ctx["middleware"]
    rl = app_ctx["rate_limiter"]
    client = app_ctx["client"]

    # Configure strict auth bucket: capacity=3, refill=0.01
    strict_limiter = rl.InMemoryRateLimiterBackend(capacity=3, refill_rate=0.01)
    monkeypatch.setattr(mw, "_auth_rate_limiter", strict_limiter)
    monkeypatch.setenv("TRUST_PROXY_COUNT", "0")

    for i in range(3):
        # Attacker attempts to spoof X-Forwarded-For on every request
        r = client.post(
            "/api/auth/login",
            json={"email": "nobody@example.com", "password": "wrong"},
            headers={"X-Forwarded-For": f"203.0.113.{i + 10}"},
        )
        assert r.status_code == 401

    # 4th request from same remote_addr with a new spoofed X-Forwarded-For must be rate-limited (429)
    r4 = client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "wrong"},
        headers={"X-Forwarded-For": "198.51.100.99"},
    )
    assert r4.status_code == 429
    assert "Retry-After" in r4.headers

    # With TRUST_PROXY_COUNT=1, right-most hop is used so client-prepended spoofed IPs do not bypass limit
    proxy_limiter = rl.InMemoryRateLimiterBackend(capacity=2, refill_rate=0.01)
    monkeypatch.setattr(mw, "_auth_rate_limiter", proxy_limiter)
    monkeypatch.setenv("TRUST_PROXY_COUNT", "1")
    for idx in range(2):
        r = client.post(
            "/api/auth/login",
            json={"email": "nobody@example.com", "password": "wrong"},
            headers={"X-Forwarded-For": f"10.0.0.{idx + 1}, 198.51.100.50"},
        )
        assert r.status_code == 401
    r_blocked = client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "wrong"},
        headers={"X-Forwarded-For": "10.0.0.99, 198.51.100.50"},
    )
    assert r_blocked.status_code == 429


# =====================================================================
# TASK 1 (REAL google-auth RS256): CRYPTOGRAPHIC ID TOKEN VERIFICATION
# =====================================================================

def _generate_rsa_test_certs():
    """Generates a real RSA-2048 keypair and self-signed X.509 cert PEM for testing google-auth."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test-google-cert")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(days=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=1))
        .sign(private_key, hashes.SHA256())
    )
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")
    return private_pem, {"test-kid-1": cert_pem}


def test_google_oauth_real_google_auth_rs256_verification(app_ctx):
    """
    Exercises the real google.oauth2.id_token.verify_oauth2_token implementation
    using real RS256-signed JWTs and RSA public certificates (no mocking of verify_oauth2_token).
    """
    import time
    from google.auth import crypt as google_crypt
    from google.auth import jwt as google_jwt

    client = app_ctx["client"]
    private_pem, certs_dict = _generate_rsa_test_certs()
    signer = google_crypt.RSASigner.from_string(private_pem, key_id="test-kid-1")
    now_ts = int(time.time())

    def make_google_token(**overrides):
        claims = {
            "iss": "https://accounts.google.com",
            "aud": "test-google-client-id.apps.googleusercontent.com",
            "sub": "real-sub-999",
            "email": "real.rs256.user@gmail.com",
            "email_verified": True,
            "name": "Real RS256 User",
            "iat": now_ts - 10,
            "exp": now_ts + 300,
        }
        claims.update(overrides)
        return google_jwt.encode(signer, claims).decode("utf-8")

    with patch("google.oauth2.id_token._fetch_certs", return_value=certs_dict):
        # 1. Valid RS256 Google ID token succeeds
        valid_tok = make_google_token()
        r_ok = client.post("/api/auth/google", json={"credential": valid_tok, "email": "admin.user@example.com"})
        assert r_ok.status_code == 200
        assert r_ok.get_json()["user"]["email"] == "real.rs256.user@gmail.com"
        assert r_ok.get_json()["user"]["role"] == "candidate"

        # 2. Wrong audience rejected by real google-auth
        wrong_aud_tok = make_google_token(aud="other-client-id.apps.googleusercontent.com")
        assert client.post("/api/auth/google", json={"credential": wrong_aud_tok}).status_code == 401

        # 3. Expired token rejected by real google-auth
        expired_tok = make_google_token(iat=now_ts - 600, exp=now_ts - 120)
        assert client.post("/api/auth/google", json={"credential": expired_tok}).status_code == 401

        # 4. Wrong issuer rejected by real google-auth
        wrong_iss_tok = make_google_token(iss="https://evil.issuer.example")
        assert client.post("/api/auth/google", json={"credential": wrong_iss_tok}).status_code == 401

        # 5. Tampered signature rejected by real google-auth
        parts = valid_tok.split(".")
        tampered_tok = f"{parts[0]}.{parts[1]}.{'A' * 32}"
        assert client.post("/api/auth/google", json={"credential": tampered_tok}).status_code == 401


# =====================================================================
# TASK 5: SENSITIVE INFORMATION PROTECTION
# =====================================================================

def test_email_utils_never_logs_reset_token_or_url(caplog, capsys, monkeypatch):
    from utils import email_utils
    from config import Config

    monkeypatch.setattr(Config, "MAIL_USERNAME", None)
    monkeypatch.setattr(Config, "MAIL_PASSWORD", None)

    secret_token = "super_secret_reset_jwt_token_value_12345"
    with caplog.at_level(logging.INFO):
        result = email_utils.send_email_async(
            Config,
            "user@example.com",
            "Prep AI - Password Reset Request",
            f'<a href="https://example.com/reset-password?token={secret_token}">Reset</a>',
        )

    assert result is False
    captured = capsys.readouterr()
    combined_logs = caplog.text + captured.out + captured.err
    assert secret_token not in combined_logs
    assert "reset-password?token=" not in combined_logs


# =====================================================================
# PHASE 1.1 CLEANUP REGRESSION TESTS
# =====================================================================

def test_password_strength_enforced_on_signup_and_reset(app_ctx):
    client = app_ctx["client"]

    weak_passwords = ["Pass1", "lowercase1", "UPPERCASE1", "NoDigitsHere"]
    for weak_pw in weak_passwords:
        r_signup = client.post(
            "/api/auth/signup",
            json={"name": "Test User", "email": "pwtest@example.com", "password": weak_pw},
        )
        assert r_signup.status_code == 400

    # Valid password succeeds signup
    r_ok = client.post(
        "/api/auth/signup",
        json={"name": "Test User", "email": "pwtest@example.com", "password": "ValidPass1"},
    )
    assert r_ok.status_code == 201

    # Weak passwords rejected on password reset without consuming the token
    captured = {}
    with patch("routes.auth.send_password_reset_email", side_effect=lambda email, tok: captured.setdefault("token", tok)):
        assert client.post("/api/auth/forgot-password", json={"email": "pwtest@example.com"}).status_code == 200

    reset_tok = captured["token"]
    for weak_pw in weak_passwords:
        r_reset_weak = client.post(
            "/api/auth/reset-password",
            json={"token": reset_tok, "password": weak_pw},
        )
        assert r_reset_weak.status_code == 400

    # Strong password succeeds using the same valid token
    r_reset_ok = client.post(
        "/api/auth/reset-password",
        json={"token": reset_tok, "password": "NewValidPass2"},
    )
    assert r_reset_ok.status_code == 200


def test_legacy_admin_hint_and_judge_placeholder_removed(monkeypatch):
    migrate_path = os.path.join(BACKEND_DIR, "db", "migrate_admin.py")
    with open(migrate_path, "r", encoding="utf-8") as f:
        migrate_src = f.read()
    assert "admin123" not in migrate_src

    judge_path = os.path.join(BACKEND_DIR, "app", "services", "judge_service.py")
    with open(judge_path, "r", encoding="utf-8") as f:
        judge_src = f.read()
    assert "REPLACE_WITH_YOUR_KEY" not in judge_src

    monkeypatch.delenv("JUDGE0_API_KEY", raising=False)
    from app.services.judge_service import JudgeService
    res = JudgeService.execute("print(1)", "python")
    assert "error" in res
    assert "not configured" in res["error"].lower()


def test_google_oauth_blocks_admin_case_variants_and_preserves_role(app_ctx):
    client = app_ctx["client"]
    store = app_ctx["store"]
    admin_before = store["users"]["admin.user@example.com"]

    # Seed mixed-case DB admin email & case-variant admin role (simulating legacy/manual Neon rows)
    mixed_admin_id = str(uuid.uuid4())
    store["users"]["MixedCase.Admin@Example.COM"] = {
        "id": mixed_admin_id,
        "name": "Mixed Case Admin",
        "email": "MixedCase.Admin@Example.COM",
        "password_hash": generate_password_hash("AdminPass123!"),
        "role": " Admin ",
        "is_verified": True,
        "email_verified": True,
        "onboarding_completed": True,
        "created_at": datetime.now(timezone.utc),
    }

    # 1. Existing lowercase admin Google login -> 403, repeated attempts blocked, role unchanged
    admin_claims = {
        "iss": "https://accounts.google.com",
        "aud": "test-google-client-id.apps.googleusercontent.com",
        "sub": "sub-admin-1",
        "email": "ADMIN.USER@EXAMPLE.COM",
        "email_verified": True,
        "name": "Admin User",
        "role": "candidate",  # Even if Google profile somehow included a role claim
    }
    with patch("routes.auth.id_token.verify_oauth2_token", return_value=admin_claims):
        for _ in range(2):
            r = client.post("/api/auth/google", json={"credential": "admin.tok", "role": "candidate"})
            assert r.status_code == 403
            body = r.get_json()
            assert "token" not in body
    assert store["users"]["admin.user@example.com"]["role"] == "admin"
    assert store["users"]["admin.user@example.com"]["id"] == admin_before["id"]

    # 2. Mixed-case DB admin email + role ' Admin ' -> MUST match via LOWER(TRIM(email)), return 403, never create duplicate
    mixed_claims = {
        "iss": "https://accounts.google.com",
        "aud": "test-google-client-id.apps.googleusercontent.com",
        "sub": "sub-admin-2",
        "email": "mixedcase.admin@example.com",
        "email_verified": True,
        "name": "Mixed Case Admin",
    }
    user_count_before = len(store["users"])
    with patch("routes.auth.id_token.verify_oauth2_token", return_value=mixed_claims):
        r2 = client.post("/api/auth/google", json={"credential": "mixed.admin.tok"})
        assert r2.status_code == 403
        assert "token" not in r2.get_json()
    assert len(store["users"]) == user_count_before
    assert store["users"]["MixedCase.Admin@Example.COM"]["role"] == " Admin "

    # 3. Existing candidate Google login succeeds with role == 'candidate' (ignoring client role='admin')
    cand_claims = {
        "iss": "https://accounts.google.com",
        "aud": "test-google-client-id.apps.googleusercontent.com",
        "sub": "sub-cand-1",
        "email": "Candidate@Example.com",
        "email_verified": True,
        "name": "Candidate User",
        "role": "admin",
    }
    with patch("routes.auth.id_token.verify_oauth2_token", return_value=cand_claims):
        r3 = client.post("/api/auth/google", json={"credential": "cand.tok", "role": "admin"})
        assert r3.status_code == 200
        body3 = r3.get_json()
        assert body3["user"]["id"] == app_ctx["candidate_id"]
        assert body3["user"]["role"] == "candidate"
        assert "token" in body3

    # 4. Non-admin non-candidate custom role also blocked
    mod_id = str(uuid.uuid4())
    store["users"]["staff@example.com"] = {
        "id": mod_id,
        "name": "Staff",
        "email": "staff@example.com",
        "password_hash": generate_password_hash("StaffPass123!"),
        "role": "moderator",
        "is_verified": True,
        "email_verified": True,
        "onboarding_completed": True,
        "created_at": datetime.now(timezone.utc),
    }
    with patch(
        "routes.auth.id_token.verify_oauth2_token",
        return_value={
            "iss": "https://accounts.google.com",
            "aud": "test-google-client-id.apps.googleusercontent.com",
            "sub": "sub-staff",
            "email": "staff@example.com",
            "email_verified": True,
        },
    ):
        r4 = client.post("/api/auth/google", json={"credential": "staff.tok"})
        assert r4.status_code == 403
        assert store["users"]["staff@example.com"]["role"] == "moderator"
