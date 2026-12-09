"""The Brevo email backend. `urllib.request.urlopen` is replaced: nothing is sent over the network."""

import io
import json
import logging
import socket
import urllib.error

import pytest
from pydantic import ValidationError

from app.config import Settings, check_production_settings, settings
from app.services import email_service
from app.services.email_service import EmailDeliveryError

FAKE_KEY = "xkeysib-test-not-a-real-key"


class _Calls(list):
    respond: dict


class FakeReply:
    def __init__(self, status: int, body: dict):
        self.status = status
        self._body = json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def brevo(monkeypatch):
    """EMAIL_BACKEND=brevo with a fake key; returns the list of requests the code tried to make."""
    monkeypatch.setattr(settings, "EMAIL_BACKEND", "brevo")
    monkeypatch.setattr(settings, "BREVO_API_KEY", FAKE_KEY)
    monkeypatch.setattr(settings, "BREVO_FROM", "UOMi Team <no-reply@uomi.test>")
    calls = _Calls()
    state = {"respond": lambda request: FakeReply(201, {"messageId": "<abc@smtp-relay.mailin.fr>"})}

    def fake_urlopen(request, timeout=None, context=None):
        calls.append({"request": request, "timeout": timeout, "context": context})
        return state["respond"](request)

    monkeypatch.setattr(email_service.urllib.request, "urlopen", fake_urlopen)
    calls.respond = state
    return calls


def _http_error(status: int, body: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(settings.BREVO_API_URL, status, "error", {}, io.BytesIO(json.dumps(body).encode()))


def _respond_with(brevo, outcome):
    def respond(_request):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    brevo.respond["respond"] = respond


# --- success ----------------------------------------------------------------------------------------------


def test_brevo_success_sends_the_right_request(brevo, caplog):
    caplog.set_level(logging.INFO, logger="uomi.email")
    email_service.send_email("kabir@example.com", "Verify your UOMi email address", "Your code is 123456", "<p>123456</p>")

    assert len(brevo) == 1
    request = brevo[0]["request"]
    assert request.full_url == "https://api.brevo.com/v3/smtp/email"
    assert request.full_url.startswith("https://")
    assert request.get_method() == "POST"
    assert request.get_header("Api-key") == FAKE_KEY
    assert brevo[0]["timeout"] == settings.BREVO_TIMEOUT_SECONDS
    assert brevo[0]["context"] is not None  # certificate checking on
    payload = json.loads(request.data)
    assert payload == {
        "sender": {"email": "no-reply@uomi.test", "name": "UOMi Team"},
        "to": [{"email": "kabir@example.com"}],
        "subject": "Verify your UOMi email address",
        "textContent": "Your code is 123456",
        "htmlContent": "<p>123456</p>",
    }
    assert "accepted" in caplog.text and "smtp-relay" in caplog.text


def test_brevo_sender_without_a_name_uses_the_app_name(brevo, monkeypatch):
    monkeypatch.setattr(settings, "BREVO_FROM", "no-reply@uomi.test")
    email_service.send_email("a@example.com", "s", "b")
    payload = json.loads(brevo[0]["request"].data)
    assert payload["sender"] == {"email": "no-reply@uomi.test", "name": settings.APP_NAME}
    assert "htmlContent" not in payload


# --- failures ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "reason", "temporary"),
    [
        (401, {"code": "unauthorized", "message": "Key not found"}, "auth", False),
        (403, {"code": "permission_denied", "message": "IP not authorised"}, "auth", False),
        (
            400,
            {"code": "invalid_parameter", "message": "Sending has been rejected because the sender you used no-reply@uomi.test is not valid."},
            "sender",
            False,
        ),
        (400, {"code": "invalid_parameter", "message": "email is not valid in to"}, "rejected", False),
        (429, {"code": "too_many_requests", "message": "slow down"}, "rate_limited", True),
        (500, {"code": "internal_error", "message": "oops"}, "provider", True),
        (502, {}, "provider", True),
    ],
)
def test_brevo_refusals_raise(brevo, status, body, reason, temporary):
    _respond_with(brevo, _http_error(status, body))
    with pytest.raises(EmailDeliveryError) as raised:
        email_service.send_email("a@example.com", "s", "Your code is 654321")
    assert raised.value.reason == reason
    assert raised.value.temporary is temporary


def test_invalid_api_key_is_reported_and_the_key_is_never_logged(brevo, caplog):
    caplog.set_level(logging.DEBUG)
    _respond_with(brevo, _http_error(401, {"code": "unauthorized", "message": "Key not found"}))
    with pytest.raises(EmailDeliveryError) as raised:
        email_service.send_email("kabir@example.com", "s", "Your code is 654321")
    assert raised.value.reason == "auth"
    assert FAKE_KEY not in caplog.text
    assert "654321" not in caplog.text  # the code is never logged
    assert "kabir@example.com" not in caplog.text  # only the masked address
    assert "ka***@example.com" in caplog.text


@pytest.mark.parametrize(
    "error",
    [
        socket.timeout("timed out"),
        TimeoutError("timed out"),
        urllib.error.URLError(socket.gaierror("name not known")),
        ConnectionResetError("reset"),
    ],
)
def test_network_failures_raise_and_are_not_retried(brevo, error):
    _respond_with(brevo, error)
    with pytest.raises(EmailDeliveryError) as raised:
        email_service.send_email("a@example.com", "s", "b")
    assert raised.value.reason == "network"
    assert raised.value.temporary is True
    assert len(brevo) == 1  # no automatic retry: it could send the email twice


def test_unexpected_success_status_is_not_treated_as_sent(brevo):
    _respond_with(brevo, FakeReply(204, {}))
    with pytest.raises(EmailDeliveryError) as raised:
        email_service.send_email("a@example.com", "s", "b")
    assert raised.value.reason == "provider"


def test_missing_key_at_send_time_is_a_config_error(brevo, monkeypatch):
    monkeypatch.setattr(settings, "BREVO_API_KEY", "")
    with pytest.raises(EmailDeliveryError) as raised:
        email_service.send_email("a@example.com", "s", "b")
    assert raised.value.reason == "config"
    assert brevo == []


# --- configuration ----------------------------------------------------------------------------------------

BASE = {"SECRET_KEY": "t3st-only-Kq8#vZ2!mW9@pL4$xR7^nB5&", "ENVIRONMENT": "test", "BCRYPT_ROUNDS": 4}


def test_brevo_backend_requires_key_and_sender():
    with pytest.raises(ValidationError, match="BREVO_API_KEY and BREVO_FROM"):
        Settings(_env_file=None, EMAIL_BACKEND="brevo", **BASE)
    with pytest.raises(ValidationError, match="BREVO_FROM"):
        Settings(_env_file=None, EMAIL_BACKEND="brevo", BREVO_API_KEY=FAKE_KEY, **BASE)
    with pytest.raises(ValidationError, match="email address"):
        Settings(_env_file=None, EMAIL_BACKEND="brevo", BREVO_API_KEY=FAKE_KEY, BREVO_FROM="UOMi", **BASE)
    ok = Settings(_env_file=None, EMAIL_BACKEND="brevo", BREVO_API_KEY=FAKE_KEY, BREVO_FROM="no-reply@uomi.test", **BASE)
    assert ok.EMAIL_BACKEND == "brevo"


def test_brevo_url_must_be_https():
    with pytest.raises(ValidationError, match="https"):
        Settings(_env_file=None, BREVO_API_URL="http://api.brevo.com/v3/smtp/email", **BASE)


def test_unknown_backend_is_refused():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, EMAIL_BACKEND="sendgrid", **BASE)


def test_production_accepts_brevo_and_refuses_console():
    prod = {
        "SECRET_KEY": "Zr8#Lq2!Vw9@Kp4$Xm7^Nb5&Hc3*Jd6(Tf",
        "OTP_HMAC_KEY": "Pq7!Ws3@Ek9#Ry2$Ut5%Io8^Al1&Sd4*Fg",
        "ENVIRONMENT": "production",
        "BCRYPT_ROUNDS": 12,
    }
    brevo_settings = Settings(_env_file=None, EMAIL_BACKEND="brevo", BREVO_API_KEY=FAKE_KEY, BREVO_FROM="no-reply@uomi.test", **prod)
    check_production_settings(brevo_settings)  # no problems
    console_settings = Settings(_env_file=None, EMAIL_BACKEND="console", **prod)
    with pytest.raises(RuntimeError, match="EMAIL_BACKEND is 'console'"):
        check_production_settings(console_settings)


# --- end to end through the Brevo backend (HTTP mocked) ---------------------------------------------------


def _code_from(call) -> str:
    import re

    return re.search(r"\b(\d{6})\b", json.loads(call["request"].data)["textContent"]).group(1)


def test_signup_and_reset_end_to_end_through_brevo(client, brevo):
    from conftest import NEW_PASSWORD, PASSWORD, signup_body
    from app.utils.rate_limit import limiter

    started = client.post("/auth/register", json=signup_body(1))
    assert started.status_code == 202
    assert len(brevo) == 1
    payload = json.loads(brevo[0]["request"].data)
    assert payload["to"] == [{"email": "tester1@example.com"}] and "Verify" in payload["subject"]
    verified = client.post("/auth/register/verify", json={"pending_id": started.json()["pending_id"], "code": _code_from(brevo[0])})
    assert verified.status_code == 201
    limiter.reset()

    forgot = client.post("/auth/forgot", json={"username": "tester1"})
    assert forgot.status_code == 202 and len(brevo) == 2
    assert "Reset" in json.loads(brevo[1]["request"].data)["subject"]
    token = client.post("/auth/verify-otp", json={"reset_id": forgot.json()["reset_id"], "code": _code_from(brevo[1])}).json()["reset_token"]
    reset = client.post("/auth/reset", json={"reset_token": token, "new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD})
    assert reset.status_code == 200
    assert len(brevo) == 3 and "password was changed" in json.loads(brevo[2]["request"].data)["subject"]
    assert client.post("/auth/login", json={"username": "tester1", "password": PASSWORD}).status_code == 401
    assert client.post("/auth/login", json={"username": "tester1", "password": NEW_PASSWORD}).status_code == 200


def test_signup_with_a_rejected_brevo_key_returns_email_not_sent(client, brevo, caplog):
    from conftest import signup_body

    caplog.set_level(logging.DEBUG)
    _respond_with(brevo, _http_error(401, {"code": "unauthorized", "message": "Key not found"}))
    reply = client.post("/auth/register", json=signup_body(1))
    assert reply.status_code == 503
    assert reply.json()["detail"]["code"] == "email_not_sent"
    assert FAKE_KEY not in caplog.text
    assert _code_from(brevo[0]) not in caplog.text
