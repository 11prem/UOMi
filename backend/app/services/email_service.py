"""Sending email (the one-time codes and security notices). Three backends, chosen by EMAIL_BACKEND:

  console  writes the message to the server log. Development only: it puts the one-time code in the log, so
           `ENVIRONMENT=production` refuses to start with it.
  brevo    sends through the Brevo transactional email API over HTTPS (BREVO_API_KEY, BREVO_FROM). Standard library only.
  smtp     sends through the SMTP server in SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASSWORD (standard library only).

`send_email` returns only when the provider ACCEPTED the message. Any refusal or failure raises `EmailDeliveryError`, so
a caller never tells a person "code sent" for an email the provider rejected. Accepted is not the same as delivered: the
provider can still bounce it, or the inbox can file it as spam, after this returns.

What is logged: the backend, the outcome, the provider's error code and Brevo's message id. Never the API key, the
message body (it holds the one-time code), or the full address (only its masked form).
"""

import json
import logging
import smtplib
import socket
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import parseaddr

from app.config import settings
from app.utils.validators import mask_email

logger = logging.getLogger("uomi.email")

SMTP_TIMEOUT_SECONDS = 15


class EmailDeliveryError(Exception):
    """The provider did not accept the email.

    `reason` is one of:
      config        the backend is not set up (missing key or sender)
      auth          the API key is wrong, revoked or lacks permission (Brevo 401/403)
      sender        the From address is not a verified sender in Brevo
      rejected      the provider refused this message (bad recipient, blocked, bad request)
      rate_limited  the provider's own sending limit was hit (Brevo 429)
      provider      the provider failed (5xx, or a reply that could not be read)
      network       the provider could not be reached, or did not answer in time
    `temporary` is True when asking again later may work.
    """

    def __init__(self, reason: str, detail: str = "", *, temporary: bool = False):
        self.reason = reason
        self.detail = detail
        self.temporary = temporary
        super().__init__(f"{reason}: {detail}" if detail else reason)


def send_email(to: str, subject: str, body: str, html: str | None = None) -> None:
    """Send one email. `body` is the plain-text version; `html` is optional. Raises EmailDeliveryError on failure."""
    if settings.EMAIL_BACKEND == "console":
        # WARNING level so it shows up in the default server output. Development only: this puts
        # the one-time code in the log.
        logger.warning("[Email to %s] %s: %s", to, subject, body)
        return
    if settings.EMAIL_BACKEND == "brevo":
        _send_brevo(to, subject, body, html)
        return
    if settings.EMAIL_BACKEND == "smtp":
        _send_smtp(to, subject, body, html)
        return
    raise EmailDeliveryError("config", f"unknown EMAIL_BACKEND {settings.EMAIL_BACKEND!r}")


# --- Brevo ------------------------------------------------------------------------------------------------


def _brevo_sender() -> dict[str, str]:
    name, address = parseaddr(settings.BREVO_FROM)
    if "@" not in address:
        raise EmailDeliveryError("config", "BREVO_FROM has no email address")
    sender = {"email": address}
    sender["name"] = name or settings.APP_NAME
    return sender


def _brevo_error(status: int, payload: dict) -> EmailDeliveryError:
    """Turn a Brevo error reply into an EmailDeliveryError. Brevo replies {"code": "...", "message": "..."}."""
    code = str(payload.get("code", "")).strip()
    message = str(payload.get("message", "")).strip()[:300]
    detail = f"HTTP {status} {code}".strip()
    if status in (401, 403) or code in ("unauthorized", "permission_denied"):
        return EmailDeliveryError("auth", detail)
    if status == 429:
        return EmailDeliveryError("rate_limited", detail, temporary=True)
    if status >= 500:
        return EmailDeliveryError("provider", detail, temporary=True)
    if "sender" in message.lower():  # e.g. "Sending has been rejected because the sender you used ... is not valid"
        return EmailDeliveryError("sender", detail)
    return EmailDeliveryError("rejected", detail)


def _send_brevo(to: str, subject: str, body: str, html: str | None) -> None:
    if not settings.BREVO_API_KEY or not settings.BREVO_FROM:
        raise EmailDeliveryError("config", "BREVO_API_KEY or BREVO_FROM is not set")
    payload = {
        "sender": _brevo_sender(),
        "to": [{"email": to}],
        "subject": subject,
        "textContent": body,
    }
    if html:
        payload["htmlContent"] = html
    request = urllib.request.Request(
        settings.BREVO_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "api-key": settings.BREVO_API_KEY,
            "accept": "application/json",
            "content-type": "application/json",
        },
    )
    # No automatic retry: a timeout can happen AFTER Brevo accepted the message, and a retry would send a second email
    # (and, for a resend, a second code). The person can press "Resend code" instead.
    try:
        with urllib.request.urlopen(request, timeout=settings.BREVO_TIMEOUT_SECONDS, context=ssl.create_default_context()) as reply:
            status = reply.status
            raw = reply.read()
    except urllib.error.HTTPError as error:
        try:
            data = json.loads(error.read() or b"{}")
        except (ValueError, OSError):
            data = {}
        failure = _brevo_error(error.code, data if isinstance(data, dict) else {})
        logger.error("Brevo refused an email to %s: %s", mask_email(to), failure)
        raise failure from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, ssl.SSLError) as error:
        reason = getattr(error, "reason", error)
        failure = EmailDeliveryError("network", type(reason).__name__, temporary=True)
        logger.error("Could not reach Brevo to email %s: %s", mask_email(to), failure)
        raise failure from None

    if status not in (200, 201, 202):
        failure = EmailDeliveryError("provider", f"unexpected HTTP {status}", temporary=True)
        logger.error("Brevo gave an unexpected reply for %s: %s", mask_email(to), failure)
        raise failure
    try:
        message_id = json.loads(raw or b"{}").get("messageId", "?")
    except (ValueError, AttributeError):
        message_id = "?"
    logger.info("Brevo accepted an email to %s (messageId %s)", mask_email(to), message_id)


# --- SMTP -------------------------------------------------------------------------------------------------


def _send_smtp(to: str, subject: str, body: str, html: str | None) -> None:
    """Raises EmailDeliveryError on failure. The message is never logged."""
    message = EmailMessage()
    message["From"] = settings.SMTP_FROM
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    if html:
        message.add_alternative(html, subtype="html")
    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS) as server:
            if settings.SMTP_STARTTLS:
                server.starttls(context=ssl.create_default_context())
            if settings.SMTP_USER:
                server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(message)
    except smtplib.SMTPAuthenticationError:
        logger.error("SMTP login failed while emailing %s", mask_email(to))
        raise EmailDeliveryError("auth", "SMTP login failed") from None
    except smtplib.SMTPRecipientsRefused:
        logger.error("SMTP refused the recipient %s", mask_email(to))
        raise EmailDeliveryError("rejected", "recipient refused") from None
    except smtplib.SMTPSenderRefused:
        logger.error("SMTP refused the sender address")
        raise EmailDeliveryError("sender", "sender refused") from None
    except (smtplib.SMTPException, OSError) as error:  # the traceback never holds the body, only the error
        logger.error("Could not send an email to %s through SMTP: %s", mask_email(to), type(error).__name__)
        raise EmailDeliveryError("network", type(error).__name__, temporary=True) from None
