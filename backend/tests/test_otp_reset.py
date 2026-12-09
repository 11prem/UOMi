"""Forgot password: /auth/forgot -> /auth/verify-otp -> /auth/reset, plus /auth/otp/resend for a reset."""

import threading
from datetime import timedelta

from sqlalchemy import select, update

from app import database
from app.config import settings
from app.models.user import User
from app.services.email_service import EmailDeliveryError
from conftest import NEW_PASSWORD, PASSWORD, register_and_verify


def _user(username: str) -> User:
    with database.SessionLocal() as db:
        return db.scalar(select(User).where(User.username == username))


def _shift(username: str, column: str, seconds: int) -> None:
    with database.SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == username))
        db.execute(update(User).where(User.id == user.id).values({column: getattr(user, column) + timedelta(seconds=seconds)}))
        db.commit()


def _forgot(client, username="tester1"):
    reply = client.post("/auth/forgot", json={"username": username})
    assert reply.status_code == 202, reply.text
    return reply.json()


def _verified_token(client, sent, username="tester1") -> str:
    started = _forgot(client, username)
    reply = client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": sent.last_code()})
    assert reply.status_code == 200, reply.text
    return reply.json()["reset_token"]


def _reset(client, token, password=NEW_PASSWORD):
    return client.post("/auth/reset", json={"reset_token": token, "new_password": password, "confirm_password": password})


def _login(client, password, username="tester1"):
    return client.post("/auth/login", json={"username": username, "password": password})


# --- request ----------------------------------------------------------------------------------------------


def test_forgot_emails_a_separate_reset_code(client, sent):
    register_and_verify(client, sent)
    sent.clear()
    started = _forgot(client)
    assert started["reset_id"].startswith("pw_")
    assert started["masked_email"] == "te*****@example.com"
    assert len(sent) == 1 and sent[0]["to"] == "tester1@example.com"
    assert "Reset" in sent[0]["subject"]
    assert sent[0]["html"] and sent.last_code() in sent[0]["html"]


def test_unknown_username_gets_the_same_reply_and_no_email(client, sent):
    register_and_verify(client, sent)
    sent.clear()
    real = _forgot(client, "tester1")
    fake = _forgot(client, "nobody_here")
    assert set(real) == set(fake)
    assert real["message"] == fake["message"]
    assert fake["reset_id"].startswith("pw_") and "@" in fake["masked_email"]
    assert len(sent) == 1  # only the real account got an email
    wrong = client.post("/auth/verify-otp", json={"reset_id": fake["reset_id"], "code": "123456"})
    assert wrong.status_code == 400 and wrong.json()["detail"]["code"] == "invalid_code"


def test_forgot_reply_is_the_same_when_the_provider_fails(client, sent):
    """The reset email is sent after the reply: a provider failure must not reveal that the account exists."""
    register_and_verify(client, sent)
    sent.fail_with = EmailDeliveryError("rejected", "HTTP 400")
    reply = client.post("/auth/forgot", json={"username": "tester1"})
    assert reply.status_code == 202


# --- verify -----------------------------------------------------------------------------------------------


def test_correct_reset_code_gives_a_reset_token(client, sent):
    register_and_verify(client, sent)
    started = _forgot(client)
    reply = client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": sent.last_code()})
    assert reply.status_code == 200
    assert reply.json()["reset_token"]
    assert reply.json()["expires_in_seconds"] == settings.RESET_SESSION_TIMEOUT_MINUTES * 60


def test_wrong_reset_code_is_rejected(client, sent):
    register_and_verify(client, sent)
    started = _forgot(client)
    wrong = "000000" if sent.last_code() != "000000" else "111111"
    reply = client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": wrong})
    assert reply.status_code == 400 and reply.json()["detail"]["code"] == "invalid_code"


def test_expired_reset_code_is_rejected(client, sent):
    register_and_verify(client, sent)
    started = _forgot(client)
    code = sent.last_code()
    _shift("tester1", "reset_code_expires_at", -(settings.OTP_TTL_MINUTES * 60 + 1))
    reply = client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": code})
    assert reply.status_code == 400 and reply.json()["detail"]["code"] == "code_expired"


def test_reset_code_cannot_be_reused(client, sent):
    register_and_verify(client, sent)
    started = _forgot(client)
    code = sent.last_code()
    assert client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": code}).status_code == 200
    again = client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": code})
    assert again.status_code == 400 and again.json()["detail"]["code"] == "verification_expired"


def test_reset_code_cannot_verify_a_signup(client, sent):
    register_and_verify(client, sent)
    started = _forgot(client)
    reply = client.post("/auth/register/verify", json={"pending_id": started["reset_id"], "code": sent.last_code()})
    assert reply.status_code in (404, 422)


def test_forged_reset_id_is_rejected(client, sent):
    register_and_verify(client, sent)
    started = _forgot(client)
    forged = started["reset_id"][:-2] + ("AA" if not started["reset_id"].endswith("AA") else "BB")
    reply = client.post("/auth/verify-otp", json={"reset_id": forged, "code": sent.last_code()})
    assert reply.status_code in (400, 404)


def test_too_many_wrong_reset_codes_lock(client, sent):
    register_and_verify(client, sent)
    started = _forgot(client)
    code = sent.last_code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(settings.OTP_MAX_ATTEMPTS - 1):
        client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": wrong})
    locked = client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": wrong})
    assert locked.status_code == 429 and locked.json()["detail"]["code"] == "otp_locked"
    assert client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": code}).status_code == 429


def test_parallel_reset_verifications_issue_one_token(client, sent):
    register_and_verify(client, sent)
    started = _forgot(client)
    code = sent.last_code()
    barrier = threading.Barrier(4)
    results = []

    def attempt():
        barrier.wait()
        results.append(client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": code}).status_code)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(200) == 1


# --- resend -----------------------------------------------------------------------------------------------


def test_reset_resend_respects_the_cooldown_then_sends_a_new_code(client, sent):
    register_and_verify(client, sent)
    sent.clear()
    started = _forgot(client)
    too_soon = client.post("/auth/otp/resend", json={"id": started["reset_id"]})
    assert too_soon.status_code == 429 and too_soon.json()["detail"]["code"] == "resend_too_soon"
    _shift("tester1", "reset_code_expires_at", -(settings.OTP_RESEND_COOLDOWN_SECONDS + 1))
    ok = client.post("/auth/otp/resend", json={"id": started["reset_id"]})
    assert ok.status_code == 200
    assert len(sent) == 2 and "Reset" in sent[-1]["subject"]
    verify = client.post("/auth/verify-otp", json={"reset_id": started["reset_id"], "code": sent.last_code()})
    assert verify.status_code == 200


# --- reset ------------------------------------------------------------------------------------------------


def test_full_reset_changes_the_password_and_sends_a_notice(client, sent):
    register_and_verify(client, sent)
    sent.clear()
    token = _verified_token(client, sent)
    reply = _reset(client, token)
    assert reply.status_code == 200
    assert reply.json() == {"message": "Password updated. Please sign in.", "username": "tester1"}
    assert sent[-1]["subject"] == f"Your {settings.APP_NAME} password was changed"
    assert NEW_PASSWORD not in sent[-1]["body"] and NEW_PASSWORD not in sent[-1]["html"]
    assert _login(client, PASSWORD).status_code == 401  # the old password no longer works
    assert _login(client, NEW_PASSWORD).status_code == 200


def test_reset_ends_existing_sessions(client, sent):
    register_and_verify(client, sent)
    session = _login(client, PASSWORD).json()
    _reset(client, _verified_token(client, sent))
    refreshed = client.post("/auth/refresh", json={"refresh_token": session["refresh_token"]})
    assert refreshed.status_code == 401


def test_reset_without_verification_is_refused(client, sent):
    register_and_verify(client, sent)
    _forgot(client)
    for token in ("not-a-token", "x" * 43):
        reply = _reset(client, token)
        assert reply.status_code == 400 and reply.json()["detail"]["code"] == "reset_session_expired"
    assert _login(client, PASSWORD).status_code == 200  # unchanged


def test_reset_token_works_once(client, sent):
    register_and_verify(client, sent)
    token = _verified_token(client, sent)
    assert _reset(client, token).status_code == 200
    again = _reset(client, token, "An0therPass!")
    assert again.status_code == 400 and again.json()["detail"]["code"] == "reset_session_expired"
    assert _login(client, NEW_PASSWORD).status_code == 200


def test_expired_reset_token_is_refused(client, sent):
    register_and_verify(client, sent)
    token = _verified_token(client, sent)
    _shift("tester1", "reset_token_expires_at", -(settings.RESET_SESSION_TIMEOUT_MINUTES * 60 + 1))
    reply = _reset(client, token)
    assert reply.status_code == 400 and reply.json()["detail"]["code"] == "reset_session_expired"


def test_reset_password_must_match_and_be_strong(client, sent):
    register_and_verify(client, sent)
    token = _verified_token(client, sent)
    mismatch = client.post("/auth/reset", json={"reset_token": token, "new_password": NEW_PASSWORD, "confirm_password": "Different1!"})
    assert mismatch.status_code == 422
    weak = _reset(client, token, "short")
    assert weak.status_code == 422
    assert _reset(client, token).status_code == 200  # the token survived the refused tries


def test_parallel_resets_with_one_token_change_the_password_once(client, sent):
    register_and_verify(client, sent)
    token = _verified_token(client, sent)
    barrier = threading.Barrier(3)
    results = []

    def attempt(password):
        barrier.wait()
        results.append(_reset(client, token, password).status_code)

    threads = [threading.Thread(target=attempt, args=(f"Parallel{n}Pass!",)) for n in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(200) == 1


def test_password_changed_email_failure_does_not_undo_the_reset(client, sent):
    register_and_verify(client, sent)
    token = _verified_token(client, sent)
    sent.fail_with = EmailDeliveryError("network", "timeout", temporary=True)
    assert _reset(client, token).status_code == 200
    assert _login(client, NEW_PASSWORD).status_code == 200
