# ============================================================
# GUNICORN CONFIGURATION — PrepAI Single-Worker Threaded Default
# ============================================================
import os

# Server socket
bind = f"0.0.0.0:{os.getenv('PORT', '5000')}"
backlog = 2048

# Worker processes & threading model
# Default to 1 gthread worker with 8 threads so process-local InMemoryRateLimiterBackend
# and InMemoryCacheBackend stay atomic and consistent across all requests & WebSockets
# without requiring external Redis infrastructure for initial deployment.
workers = max(1, int(os.getenv("GUNICORN_WORKERS", "1")))
worker_class = "gthread"
threads = max(1, int(os.getenv("GUNICORN_THREADS", "8")))
worker_connections = 1000
timeout = 120
keepalive = 5

rate_backend = os.getenv("RATE_LIMIT_BACKEND", "memory").strip().lower()
if workers > 1 and rate_backend != "redis":
    raise RuntimeError(
        "FATAL: GUNICORN_WORKERS > 1 requires RATE_LIMIT_BACKEND=redis with REDIS_URL; "
        "set GUNICORN_WORKERS=1 for single-instance in-memory security state."
    )

# Worker Recycling (prevents memory leaks over long sessions)
max_requests = 1000
max_requests_jitter = 50

# Logging
accesslog = "-"
errorlog = "-"
loglevel = "info"
access_log_format = '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" (%(L)ss)'

# Process naming
proc_name = "prepai_api_cluster"
