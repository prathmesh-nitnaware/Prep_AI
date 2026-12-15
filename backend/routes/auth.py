"""
routes/auth.py — Auth routes using Neon PostgreSQL with enhanced security
"""
import hashlib
import hmac
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from flask import Blueprint, request, jsonify
from google.auth.exceptions import GoogleAuthError
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from werkzeug.security import check_password_hash

from config import Config
from models.user_model import create_user, get_user_by_email, verify_user, update_password
from utils.auth_helpers import extract_bearer_token, decode_access_token
from utils.cache import default_cache
from utils.email_utils import send_password_reset_email
from utils.middleware import auth_rate_limit

auth_bp = Blueprint("auth", __name__)
logger = logging.getLogger(__name__)

EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$")
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")


def _password_fingerprint(password_hash: str) -> str:
    return hashlib.sha256((password_hash or "").encode("utf-8")).hexdigest()[:16]


def _validate_password_strength(password: str) -> str | None:
    if len(password) < 8:
        return "Password must be at least 8 characters long."
    if len(password) > 128:
        return "Password exceeds maximum allowed length."
    if not re.search(r"[A-Z]", password) or not re.search(r"[a-z]", password) or not re.search(r"\d", password):
        return "Password must include at least one uppercase letter, one lowercase letter, and one digit."
    return None


def _issue_access_token(email: str) -> str:
    return jwt.encode(
        {
            "email": email,
            "type": "access",
            "exp": datetime.now(timezone.utc) + timedelta(hours=24),
        },
        Config.get_secret_key(),
        algorithm="HS256",
    )


@auth_bp.route("/signup", methods=["POST"])
@auth_rate_limit
def signup():
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        email = str(data.get("email", "")).strip().lower()
        password = str(data.get("password", ""))

        if not email or not password:
            return jsonify({"error": "Email and password are required"}), 400

        if not EMAIL_REGEX.match(email):
            return jsonify({"error": "Please provide a valid email address."}), 400

        pw_error = _validate_password_strength(password)
        if pw_error:
            return jsonify({"error": pw_error}), 400

        name = str(data.get("name", email.split("@")[0])).strip()[:100]

        if get_user_by_email(email):
            return jsonify({"error": "An account with this email already exists."}), 409

        create_user(name, email, password)

        return jsonify({
            "message": "Account created successfully. You can now log in.",
            "email_verification_required": False
        }), 201

    except Exception as e:
        logger.error("Signup Error: %s", type(e).__name__)
        return jsonify({"error": "Signup failed. Please try again."}), 500


@auth_bp.route("/login", methods=["POST"])
@auth_rate_limit
def login():
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        email = str(data.get("email", "")).strip().lower()
        password = str(data.get("password", ""))

        if not email or not password:
            return jsonify({"error": "Email and password are required"}), 400

        user = get_user_by_email(email)

        # Uniform error message to prevent account enumeration
        if not user:
            return jsonify({"error": "Invalid email or password"}), 401

        stored_hash = user.get("password_hash") or user.get("password", "")
        if not check_password_hash(stored_hash, password):
            return jsonify({"error": "Invalid email or password"}), 401

        token = _issue_access_token(email)

        return jsonify({
            "token": token,
            "user": {
                "email": email,
                "name": user.get("name", email.split("@")[0]),
                "role": user.get("role", "candidate"),
                "onboarding_completed": user.get("onboarding_completed", False),
                "is_verified": user.get("is_verified", True),
            }
        })

    except Exception as e:
        logger.error("Login Error: %s", type(e).__name__)
        return jsonify({"error": "Login failed. Please try again."}), 500


@auth_bp.route("/verify-email", methods=["POST"])
@auth_rate_limit
def verify_email():
    """Backward compatibility route for existing verification links."""
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        token = data.get("token")
        if not token or not isinstance(token, str):
            return jsonify({"error": "Missing token"}), 400

        try:
            payload = jwt.decode(
                token,
                Config.get_secret_key(),
                algorithms=["HS256"],
                options={"require": ["exp"]},
            )
        except jwt.ExpiredSignatureError:
            return jsonify({"error": "Verification link has expired"}), 400
        except jwt.InvalidTokenError:
            return jsonify({"error": "Invalid verification link"}), 400

        if payload.get("type") != "verify":
            return jsonify({"error": "Invalid token type"}), 400

        email = str(payload.get("email", "")).strip().lower()
        user = get_user_by_email(email)
        if not user:
            return jsonify({"error": "User not found"}), 404

        verify_user(email)
        return jsonify({
            "message": "Email verified successfully",
            "verified": True,
            "already_verified": True
        }), 200

    except Exception as e:
        logger.error("Verification Error: %s", type(e).__name__)
        return jsonify({"error": "Verification failed"}), 500


@auth_bp.route("/resend-verification", methods=["POST"])
@auth_rate_limit
def resend_verification():
    """
    Email verification is disabled in the current deployment.
    Returns an immediate safe response with 0 emails sent and 0 tokens generated.
    """
    return jsonify({
        "message": "Email verification is currently disabled.",
        "email_verification_disabled": True,
        "already_verified": True
    }), 200


@auth_bp.route("/me", methods=["GET"])
def get_current_user():
    """Returns authoritative user state from Neon PostgreSQL."""
    token_str = extract_bearer_token(request.headers.get("Authorization"))
    if not token_str:
        return jsonify({"error": "Token missing"}), 401
    try:
        data = decode_access_token(token_str)
        email = data["email"].strip().lower()
        user = get_user_by_email(email)
        if not user:
            return jsonify({"error": "User not found"}), 401

        return jsonify({
            "user": {
                "id": str(user.get("id")),
                "email": email,
                "name": user.get("name", email.split("@")[0]),
                "role": user.get("role", "candidate"),
                "is_verified": user.get("is_verified", False),
                "email_verified": user.get("email_verified", user.get("is_verified", False)),
                "onboarding_completed": user.get("onboarding_completed", False),
                "education": user.get("education", ""),
                "current_job": user.get("current_job", ""),
                "target_job": user.get("target_job", ""),
                "bio": user.get("bio", ""),
            }
        }), 200
    except jwt.ExpiredSignatureError:
        return jsonify({"error": "Token expired"}), 401
    except jwt.InvalidTokenError as exc:
        msg = "Invalid token purpose" if "purpose" in str(exc).lower() else "Invalid token"
        return jsonify({"error": msg}), 401
    except Exception:
        return jsonify({"error": "Invalid token"}), 401


@auth_bp.route("/forgot-password", methods=["POST"])
@auth_rate_limit
def forgot_password():
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        email = str(data.get("email", "")).strip().lower()
        if not email:
            return jsonify({"error": "Email is required"}), 400

        user = get_user_by_email(email)
        if user:
            stored_hash = user.get("password_hash") or user.get("password", "")
            token = jwt.encode(
                {
                    "email": email,
                    "type": "reset",
                    "pwd_fp": _password_fingerprint(stored_hash),
                    "jti": secrets.token_urlsafe(16),
                    "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
                },
                Config.get_secret_key(),
                algorithm="HS256",
            )
            send_password_reset_email(email, token)

        return jsonify({"message": "If an account with that email exists, a password reset link has been sent."}), 200

    except Exception:
        return jsonify({"error": "Request failed"}), 500


@auth_bp.route("/reset-password", methods=["POST"])
@auth_rate_limit
def reset_password():
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        token = data.get("token")
        new_password = str(data.get("password", ""))

        if not token or not isinstance(token, str) or not new_password:
            return jsonify({"error": "Token and new password are required"}), 400

        pw_error = _validate_password_strength(new_password)
        if pw_error:
            return jsonify({"error": pw_error}), 400

        payload = jwt.decode(
            token,
            Config.get_secret_key(),
            algorithms=["HS256"],
            options={"require": ["exp"]},
        )
        if payload.get("type") != "reset":
            return jsonify({"error": "Invalid token type"}), 400

        jti = payload.get("jti")
        if jti and default_cache.get(f"used_reset_jti:{jti}"):
            return jsonify({"error": "Reset link has already been used"}), 400

        email = str(payload.get("email", "")).strip().lower()
        user = get_user_by_email(email)
        if not user:
            return jsonify({"error": "User not found"}), 404

        stored_hash = user.get("password_hash") or user.get("password", "")
        expected_fp = _password_fingerprint(stored_hash)
        token_fp = str(payload.get("pwd_fp", ""))
        if not token_fp or not hmac.compare_digest(token_fp, expected_fp):
            return jsonify({"error": "Reset link has already been used"}), 400

        update_password(email, new_password)
        if jti:
            default_cache.set(f"used_reset_jti:{jti}", True, ttl=900.0)

        return jsonify({"message": "Password reset successfully"}), 200

    except jwt.ExpiredSignatureError:
        return jsonify({"error": "Reset link has expired"}), 400
    except jwt.InvalidTokenError:
        return jsonify({"error": "Invalid reset link"}), 400
    except Exception:
        return jsonify({"error": "Password reset failed"}), 500


@auth_bp.route("/google", methods=["POST"])
@auth_rate_limit
def google_auth():
    """
    Google OAuth Sign-In / Sign-Up handler.
    Verifies a signed Google ID token server-side and derives identity strictly
    from verified token claims.
    """
    try:
        data = request.get_json(silent=True)
        if data is None or not isinstance(data, dict):
            return jsonify({"error": "Missing or malformed JSON body"}), 400

        raw_token = data.get("credential") or data.get("id_token")
        if not raw_token or not isinstance(raw_token, str):
            return jsonify({"error": "Google ID token is required"}), 400

        google_client_id = (os.getenv("GOOGLE_CLIENT_ID") or Config.GOOGLE_CLIENT_ID or "").strip()
        if not google_client_id or google_client_id.startswith("<"):
            logger.error("Google OAuth attempted without GOOGLE_CLIENT_ID configured.")
            return jsonify({"error": "Google Sign-In is not configured on the server."}), 503

        try:
            idinfo = id_token.verify_oauth2_token(
                raw_token.strip(),
                google_requests.Request(),
                audience=google_client_id,
            )
        except (ValueError, GoogleAuthError) as exc:
            logger.warning("Google ID token verification failed: %s", type(exc).__name__)
            return jsonify({"error": "Invalid or expired Google token"}), 401

        if idinfo.get("iss") not in GOOGLE_ISSUERS:
            logger.warning("Google ID token rejected due to unexpected issuer.")
            return jsonify({"error": "Invalid Google token issuer"}), 401

        if idinfo.get("email_verified") is not True:
            return jsonify({"error": "Google email address is not verified"}), 401

        email = str(idinfo.get("email", "")).strip().lower()
        google_sub = str(idinfo.get("sub", "")).strip()
        name = str(idinfo.get("name") or email.split("@")[0]).strip()[:100]

        if not email or not EMAIL_REGEX.match(email) or not google_sub:
            return jsonify({"error": "Verified Google token missing required identity claims"}), 401

        user = get_user_by_email(email)
        if user:
            existing_role = str(user.get("role") or "candidate").strip().lower()
            if existing_role != "candidate":
                logger.warning("Blocked non-candidate Google OAuth sign-in attempt.")
                return jsonify({"error": "Google Sign-In is restricted to candidate accounts."}), 403
        else:
            # Create candidate account with unguessable random password placeholder
            placeholder_pw = secrets.token_urlsafe(32)
            try:
                create_user(name, email, placeholder_pw)
                verify_user(email)
            except Exception:
                # Concurrent OAuth signup may collide on unique email; re-read authoritative row
                pass
            user = get_user_by_email(email)
            if not user:
                return jsonify({"error": "Google Sign-In failed. Please try again."}), 500
            created_role = str(user.get("role") or "candidate").strip().lower()
            if created_role != "candidate":
                logger.warning("Blocked non-candidate Google OAuth race attempt.")
                return jsonify({"error": "Google Sign-In is restricted to candidate accounts."}), 403

        token = _issue_access_token(email)

        return jsonify({
            "token": token,
            "user": {
                "id": str(user.get("id")),
                "email": email,
                "name": user.get("name", name),
                "role": "candidate",
                "onboarding_completed": user.get("onboarding_completed", False),
                "is_verified": True,
            }
        }), 200

    except Exception as e:
        logger.error("Google Auth Error: %s", type(e).__name__)
        return jsonify({"error": "Google Sign-In failed. Please try again."}), 500
