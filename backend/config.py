import os
from dotenv import load_dotenv

load_dotenv()

_DEV_DEFAULT_SECRET = "prepai_local_dev_secret_key_2026_minimum_32_bytes_long"


def _is_placeholder_secret(value: str) -> bool:
    if not value:
        return True
    lower = value.lower()
    return (
        value == _DEV_DEFAULT_SECRET
        or value.startswith("<")
        or "your_super_secret" in lower
        or "generate_a_secure" in lower
    )


class Config:
    ENVIRONMENT = os.getenv("ENVIRONMENT", "development").strip().lower()
    IS_PRODUCTION = ENVIRONMENT == "production"

    _raw_secret = os.getenv("SECRET_KEY", "").strip()
    if IS_PRODUCTION:
        if _is_placeholder_secret(_raw_secret) or len(_raw_secret) < 32:
            raise RuntimeError(
                "FATAL: SECRET_KEY must be set to a secure random string (min 32 characters) in production."
            )
        SECRET_KEY = _raw_secret
    else:
        SECRET_KEY = _raw_secret or _DEV_DEFAULT_SECRET

    DATABASE_URL = os.getenv("DATABASE_URL")  # Neon PostgreSQL connection string
    GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    TRUST_PROXY_COUNT = max(0, int(os.getenv("TRUST_PROXY_COUNT", "0")))
    ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "")

    OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3:8b")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    GEMINI_QUESTION_MODEL = os.getenv("GEMINI_QUESTION_MODEL", os.getenv("GEMINI_MODEL", "gemini-2.0-flash"))
    GEMINI_EVALUATION_MODEL = os.getenv("GEMINI_EVALUATION_MODEL", os.getenv("GEMINI_MODEL", "gemini-2.0-flash"))
    GEMINI_REPORT_MODEL = os.getenv("GEMINI_REPORT_MODEL", os.getenv("GEMINI_MODEL", "gemini-2.0-flash"))
    MAX_AI_RETRIES = int(os.getenv("MAX_AI_RETRIES", "2"))
    MAX_INTERVIEW_QUESTIONS = int(os.getenv("MAX_INTERVIEW_QUESTIONS", "10"))
    MAX_REPORT_GENERATIONS = int(os.getenv("MAX_REPORT_GENERATIONS", "1"))

    # Email & Authentication Policy
    EMAIL_VERIFICATION_ENABLED = os.getenv("EMAIL_VERIFICATION_ENABLED", "False").lower() in ("true", "1", "t")
    MAIL_SERVER = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    MAIL_PORT = int(os.getenv("MAIL_PORT", 587))
    MAIL_USERNAME = os.getenv("MAIL_USERNAME")
    MAIL_PASSWORD = os.getenv("MAIL_PASSWORD")
    MAIL_USE_TLS = os.getenv("MAIL_USE_TLS", "True").lower() in ("true", "1", "t")
    FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:5173")

    @classmethod
    def is_production(cls) -> bool:
        return os.getenv("ENVIRONMENT", cls.ENVIRONMENT).strip().lower() == "production"

    @classmethod
    def get_secret_key(cls) -> str:
        env_secret = os.getenv("SECRET_KEY", "").strip()
        if cls.is_production():
            if _is_placeholder_secret(env_secret) or len(env_secret) < 32:
                raise RuntimeError(
                    "FATAL: SECRET_KEY must be set to a secure random string (min 32 characters) in production."
                )
            return env_secret
        return env_secret or cls.SECRET_KEY or _DEV_DEFAULT_SECRET

    @classmethod
    def validate(cls) -> None:
        if cls.is_production():
            cls.get_secret_key()
            db_url = os.getenv("DATABASE_URL") or cls.DATABASE_URL
            if not db_url or "<DB_USER>" in db_url:
                raise RuntimeError("FATAL: DATABASE_URL must be configured in production.")
