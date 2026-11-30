"""Password-reset email over SMTP.

If SMTP is not configured (local development) the link is logged instead of mailed, so the whole
flow can still be tried end to end. It never blocks the request on missing mail settings.
"""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage

from app.config import Settings
from app.logging import get_logger

log = get_logger("nexusai.mailer")


def _send(settings: Settings, message: EmailMessage) -> None:
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, timeout=20, context=ssl.create_default_context()
        ) as server:
            server.login(settings.smtp_user, settings.smtp_pass)
            server.send_message(message)
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
            server.starttls(context=ssl.create_default_context())
            server.login(settings.smtp_user, settings.smtp_pass)
            server.send_message(message)


def build_reset_email(settings: Settings, to_email: str, reset_url: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = settings.smtp_from or settings.smtp_user
    message["To"] = to_email
    message["Subject"] = "Reset your NexusAI password"
    message.set_content(
        f"Reset your password here: {reset_url}\n\n"
        "This link expires in 1 hour. If you didn't request this, ignore this email."
    )
    message.add_alternative(
        "<p>Reset your password by clicking the link below:</p>\n"
        f'<p><a href="{reset_url}">{reset_url}</a></p>\n'
        "<p>This link expires in 1 hour. If you didn't request this, ignore this email.</p>",
        subtype="html",
    )
    return message


async def send_password_reset_email(settings: Settings, to_email: str, reset_url: str) -> bool:
    """Returns True if the email was handed to the SMTP server, False if SMTP is not set up."""
    if not (settings.smtp_host and settings.smtp_user and settings.smtp_pass):
        log.warning(
            "smtp_not_configured_logging_reset_link", to_email=to_email, reset_url=reset_url
        )
        return False
    await asyncio.to_thread(_send, settings, build_reset_email(settings, to_email, reset_url))
    return True
