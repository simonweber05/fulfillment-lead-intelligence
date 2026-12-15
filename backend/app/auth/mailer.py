from email.message import EmailMessage
import logging
import smtplib

from app.core.config import settings

logger = logging.getLogger("fli.auth.mailer")


def is_smtp_configured() -> bool:
    return bool((settings.smtp_host or "").strip())


def send_password_reset_email(
    *,
    to_email: str,
    full_name: str,
    reset_url: str,
    expires_minutes: int,
) -> bool:
    """
    Sendet eine Passwort-Zurücksetzen-E-Mail über SMTP, sofern SMTP_HOST gesetzt ist.
    Gibt True zurück, wenn eine E-Mail über SMTP versendet wurde, sonst False.
    """
    host = (settings.smtp_host or "").strip()
    if not host:
        logger.info(
            "Kein SMTP_HOST konfiguriert – Passwort-Reset-Link für %s: %s",
            to_email,
            reset_url,
        )
        return False

    greeting = f"Hallo {full_name}," if full_name else "Hallo,"
    msg = EmailMessage()
    msg["Subject"] = "Fulfillment Lead Intelligence – Passwort zurücksetzen"
    msg["From"] = settings.smtp_from
    msg["To"] = to_email

    text_body = (
        f"{greeting}\n\n"
        "für dein Konto bei Fulfillment Lead Intelligence wurde das Zurücksetzen "
        "des Passworts angefordert.\n\n"
        f"Öffne folgenden Link, um ein neues Passwort festzulegen "
        f"(gültig für {expires_minutes} Minuten):\n"
        f"{reset_url}\n\n"
        "Falls du diese Anfrage nicht gestellt hast, kannst du diese E-Mail ignorieren.\n"
    )
    msg.set_content(text_body)

    if settings.smtp_use_ssl:
        with smtplib.SMTP_SSL(
            host=host,
            port=settings.smtp_port,
            timeout=settings.smtp_timeout_seconds,
        ) as smtp:
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password or "")
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(
            host=host,
            port=settings.smtp_port,
            timeout=settings.smtp_timeout_seconds,
        ) as smtp:
            if settings.smtp_use_tls:
                smtp.starttls()
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password or "")
            smtp.send_message(msg)

    logger.info("Passwort-Reset-E-Mail via SMTP an %s versendet.", to_email)
    return True
