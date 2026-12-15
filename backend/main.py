import ipaddress
import os
from urllib.parse import urlparse
from flask import Flask, request, jsonify
from flask_cors import CORS
from app.controllers.interview_socket import sock
from routes import register_routes
from config import Config
from utils.auth_helpers import admin_required
from utils.middleware import register_request_logger, get_metrics
from extensions import init_db
from routes.interview import _cleanup_expired_recordings

_LOCALHOST_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def _is_localhost_origin(origin: str) -> bool:
    try:
        parsed = urlparse(origin)
        host = (parsed.hostname or "").lower()
        if host in _LOCALHOST_HOSTS:
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False
    except Exception:
        return False


def get_allowed_origins() -> list[str]:
    """
    Computes environment-aware CORS allowed origins.
    In production, strictly permits only explicitly configured non-localhost origins.
    """
    is_prod = Config.is_production()
    origins: list[str] = []

    def _add_origin(raw: str):
        cleaned = raw.strip().rstrip("/")
        if not cleaned or cleaned == "*":
            return
        if is_prod and _is_localhost_origin(cleaned):
            return
        if cleaned not in origins:
            origins.append(cleaned)

    frontend_url = os.getenv("FRONTEND_URL", "").strip()
    if frontend_url:
        _add_origin(frontend_url)

    extra_origins = os.getenv("ALLOWED_ORIGINS", "")
    for item in extra_origins.split(","):
        if item.strip():
            _add_origin(item)

    if not is_prod:
        for dev_origin in (
            "http://localhost",
            "http://127.0.0.1",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5174",
            "https://prep-ai-smoky-five.vercel.app",
        ):
            _add_origin(dev_origin)

    return origins


def create_app():
    Config.validate()
    is_prod = Config.is_production()
    allowed_origins = get_allowed_origins()

    app = Flask(__name__)
    app.config["SECRET_KEY"] = Config.get_secret_key()
    app.config["DEBUG"] = False if is_prod else (os.getenv("FLASK_DEBUG", "false").lower() in ("true", "1", "t"))
    app.config["MAX_CONTENT_LENGTH"] = 52 * 1024 * 1024  # 52MB max multipart body (50MB recording + overhead)

    @app.errorhandler(413)
    def handle_request_entity_too_large(_err):
        return jsonify({"error": "Uploaded payload exceeds maximum allowed size."}), 413

    # Primary CORS setup via flask-cors
    CORS(
        app,
        resources={r"/api/*": {"origins": allowed_origins}},
        supports_credentials=True,
        allow_headers=["Content-Type", "Authorization"],
        methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    )

    # Safety net: inject CORS & baseline security headers
    @app.after_request
    def inject_security_and_cors_headers(response):
        origin = request.headers.get("Origin", "").rstrip("/")
        if origin and origin in allowed_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            response.vary.add("Origin")

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.path.startswith("/api/auth/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    # Explicitly handle preflight OPTIONS for all /api/* routes
    @app.route("/api/<path:path>", methods=["OPTIONS"])
    def handle_options(path):
        origin = request.headers.get("Origin", "").rstrip("/")
        if origin and origin in allowed_origins:
            resp = jsonify({"status": "ok"})
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Access-Control-Allow-Credentials"] = "true"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            resp.vary.add("Origin")
            return resp, 200
        return jsonify({"error": "Origin not allowed"}), 403

    # Initialize WebSockets
    sock.init_app(app)

    # Register structured request logger
    register_request_logger(app)

    # Initialize Neon PostgreSQL schema (idempotent)
    init_db()

    # Register existing routes
    register_routes(app)

    # Purge any expired WebM session recordings on startup/restart
    _cleanup_expired_recordings()

    @app.route("/api/health")
    def health():
        return {
            "status": "production-ready",
            "ai": "active",
            "recordings_enabled": Config.is_recordings_enabled(),
        }

    @app.route("/api/metrics")
    @admin_required
    def metrics(current_user):
        """Admin-only internal metrics endpoint — cache stats, rate limiter state."""
        data = get_metrics()
        data["recordings_enabled"] = Config.is_recordings_enabled()
        return jsonify(data)

    @app.route("/api/lb-test")
    @app.route("/lb-test")
    @admin_required
    def lb_test(current_user):
        """Admin-only diagnostic endpoint to verify load balancer routing across nodes."""
        import socket
        node_id = os.getenv("NODE_ID", socket.gethostname())
        resp = jsonify({
            "status": "ok",
            "backend": node_id,
        })
        resp.headers["X-Backend-Node"] = node_id
        return resp, 200

    return app


app = create_app()

if __name__ == "__main__":
    debug_mode = False if Config.is_production() else (os.getenv("FLASK_DEBUG", "true").lower() in ("true", "1", "t"))
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)), debug=debug_mode)
