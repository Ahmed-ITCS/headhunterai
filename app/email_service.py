"""Verification emails: SMTP when configured, otherwise appended to var/mail.log."""

import logging
import smtplib
from email.mime.text import MIMEText
from email.utils import formatdate

from app.config import BASE_DIR, settings

logger = logging.getLogger("hh.mail")


def send_email(to: str, subject: str, body: str) -> str:
    """Returns 'smtp' or 'log' depending on the delivery path used."""
    if settings.SMTP_HOST:
        try:
            msg = MIMEText(body, "plain")
            msg["Subject"] = subject
            msg["From"] = settings.SMTP_FROM or settings.SMTP_USER or "noreply@headhunter.ai"
            msg["To"] = to
            msg["Date"] = formatdate()
            with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as server:
                server.starttls()
                if settings.SMTP_USER:
                    server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
                server.sendmail(msg["From"], [to], msg.as_string())
            return "smtp"
        except Exception as exc:  # noqa: BLE001
            logger.warning("SMTP send failed (%s); falling back to mail log", exc)

    log_path = BASE_DIR / "var" / "mail.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n{'=' * 60}\nTo: {to}\nSubject: {subject}\n\n{body}\n")
    logger.info("email logged to %s (set SMTP_HOST to send for real)", log_path)
    return "log"
