import sys
import os

# Add parent directory to path so we can import from config, models, etc.
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extensions import get_db, dict_cursor
from werkzeug.security import generate_password_hash


def setup_admin():
    admin_email = os.getenv("ADMIN_EMAIL", "").strip().lower()
    admin_password = os.getenv("ADMIN_PASSWORD", "")

    if not admin_email or not admin_password:
        raise RuntimeError("ADMIN_EMAIL and ADMIN_PASSWORD environment variables are required.")

    password_hash = generate_password_hash(admin_password)

    with get_db() as conn:
        with dict_cursor(conn) as cur:
            cur.execute("SELECT id FROM users WHERE email = %s", (admin_email,))
            existing = cur.fetchone()
            if existing:
                cur.execute(
                    "UPDATE users SET password_hash = %s, role = 'admin', is_verified = TRUE, email_verified = TRUE, onboarding_completed = TRUE WHERE email = %s",
                    (password_hash, admin_email),
                )
                print("Admin user updated.")
            else:
                cur.execute(
                    """
                    INSERT INTO users (name, email, password_hash, role, onboarding_completed, is_verified, email_verified)
                    VALUES (%s, %s, %s, 'admin', TRUE, TRUE, TRUE)
                    """,
                    ("Admin", admin_email, password_hash),
                )
                print("Admin user created.")


if __name__ == "__main__":
    setup_admin()
