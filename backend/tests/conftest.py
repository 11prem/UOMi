"""Shared fixtures for the OTP and email tests.

Every test gets an empty SQLite database in a temporary folder and empty rate-limit counters. No test sends a real email:
`sent` records what the app tried to send through `email_service.send_email`, and the Brevo tests replace
`urllib.request.urlopen`, so nothing leaves the machine.
"""

import os
import re
import tempfile

# Settings are read once, at import: set them before anything imports the app.
_TMP = tempfile.mkdtemp(prefix="uomi-tests-")
os.environ.update(
    ENVIRONMENT="test",
    DEBUG="false",
    DATABASE_URL="sqlite:///" + os.path.join(_TMP, "test.db").replace("\\", "/"),
    SECRET_KEY="t3st-only-Kq8#vZ2!mW9@pL4$xR7^nB5&",
    OTP_HMAC_KEY="",
    OTP_FIXED_CODE="",
    BCRYPT_ROUNDS="4",
    EMAIL_BACKEND="console",
    BREVO_API_KEY="",
    BREVO_FROM="",
    REMINDERS_ENABLED="false",
    RETENTION_ENABLED="false",
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import database  # noqa: E402
from app.main import app  # noqa: E402
from app.services import email_service  # noqa: E402
from app.utils.rate_limit import limiter  # noqa: E402

PASSWORD = "Passw0rd!x"
NEW_PASSWORD = "N3wPassw0rd!"


@pytest.fixture(autouse=True)
def fresh_state():
    database.Base.metadata.drop_all(bind=database.engine)
    database.Base.metadata.create_all(bind=database.engine)
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


class Outbox(list):
    """Every email the app asked to send, as dicts: to, subject, body, html."""

    fail_with: email_service.EmailDeliveryError | None = None

    def last_code(self) -> str:
        assert self, "no email was sent"
        match = re.search(r"\b(\d{6})\b", self[-1]["body"])
        assert match, "the last email has no six-digit code"
        return match.group(1)


@pytest.fixture
def sent(monkeypatch):
    outbox = Outbox()

    def fake_send(to, subject, body, html=None):
        if outbox.fail_with is not None:
            raise outbox.fail_with
        outbox.append({"to": to, "subject": subject, "body": body, "html": html})

    monkeypatch.setattr(email_service, "send_email", fake_send)
    return outbox


def signup_body(n: int = 1, **overrides) -> dict:
    body = {
        "username": f"tester{n}",
        "name": "Test User",
        "email": f"tester{n}@example.com",
        "phone": f"98765432{n:02d}",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    }
    body.update(overrides)
    return body


def register_and_verify(client, sent, n: int = 1) -> str:
    """Make an active account; returns its username."""
    reply = client.post("/auth/register", json=signup_body(n))
    assert reply.status_code == 202, reply.text
    verify = client.post("/auth/register/verify", json={"pending_id": reply.json()["pending_id"], "code": sent.last_code()})
    assert verify.status_code == 201, verify.text
    limiter.reset()  # the per-IP and per-address counters belong to the setup, not to the test
    return f"tester{n}"
