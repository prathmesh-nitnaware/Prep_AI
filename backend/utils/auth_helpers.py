"""
utils/auth_helpers.py — JWT token validation using Neon PostgreSQL
"""
import jwt
from functools import wraps
from flask import request, jsonify
from config import Config
from extensions import get_db, dict_cursor


def _get_user_by_email(email: str) -> dict | None:
    clean_email = str(email or "").strip().lower()
    if not clean_email:
        return None
    with get_db() as conn:
        with dict_cursor(conn) as cur:
            cur.execute(
                """
                SELECT * FROM users
                WHERE email = %s OR LOWER(TRIM(email)) = LOWER(TRIM(%s))
                ORDER BY (LOWER(TRIM(COALESCE(role, 'candidate'))) = 'admin') DESC, created_at ASC
                LIMIT 1
                """,
                (clean_email, clean_email),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def extract_bearer_token(auth_header: str | None) -> str | None:
    """Extracts JWT from Authorization header, strictly requiring the exact 'Bearer <token>' format."""
    if not auth_header or not isinstance(auth_header, str):
        return None
    header = auth_header.strip()
    if not header:
        return None
    parts = header.split(" ")
    if len(parts) != 2 or parts[0] != "Bearer" or not parts[1]:
        return None
    return parts[1]


def decode_access_token(token: str) -> dict:
    """
    Decodes and validates an access JWT.
    Requires HS256 signature, explicit 'exp' claim, and explicit type == 'access'.
    """
    data = jwt.decode(
        token,
        Config.get_secret_key(),
        algorithms=["HS256"],
        options={"require": ["exp"]},
    )
    if data.get("type") != "access":
        raise jwt.InvalidTokenError("Invalid token purpose")
    email = data.get("email")
    if not isinstance(email, str) or not email.strip():
        raise jwt.InvalidTokenError("Invalid token subject")
    return data


def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.method == "OPTIONS":
            return jsonify({"status": "ok"}), 200

        token = extract_bearer_token(request.headers.get("Authorization"))
        if not token:
            return jsonify({"error": "Token missing"}), 401

        try:
            data = decode_access_token(token)
            user = _get_user_by_email(data["email"].strip().lower())
            if not user:
                return jsonify({"error": "User not found"}), 401
        except jwt.ExpiredSignatureError:
            return jsonify({"error": "Token expired"}), 401
        except jwt.InvalidTokenError as exc:
            msg = "Invalid token purpose" if "purpose" in str(exc).lower() else "Invalid token"
            return jsonify({"error": msg}), 401
        except Exception:
            return jsonify({"error": "Invalid token"}), 401

        return f(user, *args, **kwargs)
    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if request.method == "OPTIONS":
            return jsonify({"status": "ok"}), 200

        token = extract_bearer_token(request.headers.get("Authorization"))
        if not token:
            return jsonify({"error": "Token missing"}), 401

        try:
            data = decode_access_token(token)
            user = _get_user_by_email(data["email"].strip().lower())
            if not user:
                return jsonify({"error": "User not found"}), 401
            if str(user.get("role") or "").strip().lower() != "admin":
                return jsonify({"error": "Admin privileges required"}), 403
        except jwt.ExpiredSignatureError:
            return jsonify({"error": "Token expired"}), 401
        except jwt.InvalidTokenError as exc:
            msg = "Invalid token purpose" if "purpose" in str(exc).lower() else "Invalid token"
            return jsonify({"error": msg}), 401
        except Exception:
            return jsonify({"error": "Invalid token"}), 401

        return f(user, *args, **kwargs)
    return decorated
