import logging
import smtplib
import threading
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from config import Config

logger = logging.getLogger(__name__)


def send_email_async(app_config, to_email, subject, body):
    """Sends an email asynchronously without logging sensitive tokens or email bodies."""
    recipient_domain = to_email.split("@")[-1] if "@" in str(to_email) else "unknown"
    try:
        if not app_config.MAIL_USERNAME or not app_config.MAIL_PASSWORD:
            logger.warning(
                "Email configuration missing; skipped outbound email delivery (recipient_domain=%s, subject=%s)",
                recipient_domain,
                subject,
            )
            return False

        msg = MIMEMultipart()
        msg["From"] = app_config.MAIL_USERNAME
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "html"))

        server = smtplib.SMTP(app_config.MAIL_SERVER, app_config.MAIL_PORT)
        if app_config.MAIL_USE_TLS:
            server.starttls()

        server.login(app_config.MAIL_USERNAME, app_config.MAIL_PASSWORD)
        server.send_message(msg)
        server.quit()
        logger.info("Email sent successfully (recipient_domain=%s, subject=%s)", recipient_domain, subject)
        return True
    except Exception as e:
        logger.error("Failed to send email (recipient_domain=%s, error_type=%s)", recipient_domain, type(e).__name__)
        return False


def send_verification_email(to_email, token):
    """
    Sends a verification email if EMAIL_VERIFICATION_ENABLED is True in Config.
    In the current general deployment, EMAIL_VERIFICATION_ENABLED defaults to False.
    """
    if not getattr(Config, "EMAIL_VERIFICATION_ENABLED", False):
        return False

    verify_url = f"{Config.FRONTEND_URL}/verify-email?token={token}"
    subject = "Verify Your Prep AI Account"
    body = f"""
    <html>
        <body>
            <h2>Welcome to Prep AI!</h2>
            <p>Please click the link below to verify your email address and activate your account:</p>
            <p><a href="{verify_url}">{verify_url}</a></p>
            <p>If you did not sign up for this account, please ignore this email.</p>
        </body>
    </html>
    """
    thread = threading.Thread(target=send_email_async, args=(Config, to_email, subject, body), daemon=True)
    thread.start()
    return True


def send_password_reset_email(to_email, token):
    """Sends an email with a password reset link."""
    reset_url = f"{Config.FRONTEND_URL}/reset-password?token={token}"
    subject = "Prep AI - Password Reset Request"
    body = f"""
    <html>
        <body>
            <h2>Password Reset Request</h2>
            <p>You recently requested to reset your password for your Prep AI account.</p>
            <p>Click the link below to reset it:</p>
            <p><a href="{reset_url}">{reset_url}</a></p>
            <p>If you did not request a password reset, please ignore this email or reply to let us know. This password reset is only valid for the next 15 minutes.</p>
        </body>
    </html>
    """

    thread = threading.Thread(target=send_email_async, args=(Config, to_email, subject, body), daemon=True)
    thread.start()
