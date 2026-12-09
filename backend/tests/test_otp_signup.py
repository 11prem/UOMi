"""Sign-up verification: POST /auth/register -> /auth/register/verify, and /auth/otp/resend."""

import re
import threading
from datetime import timedelta

from sqlalchemy import select, update

from app import database
from app.config import settings
from app.models.user import STATUS_ACTIVE, STATUS_PENDING, User
from app.services.email_service import EmailDeliveryError
from app.utils.rate_limit import limiter
from conftest import PASSWORD, signup_body


def _user(username: str) -> User | None:
    with database.SessionLocal() as db:
        return db.scalar(select(User).where(User.username == username))


def _shift_code_time(username: str, seconds: int) -> None:
    """Move the code's clock: negative = the code was sent `seconds` earlier."""
    with database.SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == username))
        db.execute(
            update(User).where(User.id == user.id).values(signup_expires_at=user.signup_expires_at + timedelta(seconds=seconds))
        )
        db.commit()


def _start(client, n=1):
    reply = client.post("/auth/register", json=signup_body(n))
    assert reply.status_code == 202, reply.text
    return reply.json()


# --- start ------------------------------------------------------------------------------------------------


def test_register_sends_a_six_digit_code_and_keeps_the_account_pending(client, sent):
    started = _start(client)
    assert started["pending_id"].startswith("su_")
    assert started["masked_email"] == "te*****@example.com"
    assert started["expires_in_seconds"] == settings.OTP_TTL_MINUTES * 60
    assert started["resend_after_seconds"] == settings.OTP_RESEND_COOLDOWN_SECONDS

    assert len(sent) == 1 and sent[0]["to"] == "tester1@example.com"
    assert "Verify" in sent[0]["subject"]
    code = sent.last_code()
    assert len(code) == 6 and code.isdigit()

    user = _user("tester1")
    assert user.status == STATUS_PENDING
    assert user.signup_code_hash and code not in user.signup_code_hash  # only a keyed hash is stored
    # Not active: cannot sign in yet.
    assert client.post("/auth/login", json={"username": "tester1", "password": PASSWORD}).status_code == 401


def test_codes_are_random(client, sent):
    for n in range(1, 4):
        _start(client, n)
    codes = {message["body"] for message in sent}
    assert len(codes) == 3


def test_correct_code_activates_and_signs_in_then_login_works(client, sent):
    started = _start(client)
    reply = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": sent.last_code()})
    assert reply.status_code == 201
    assert reply.json()["access_token"] and reply.json()["refresh_token"]
    assert _user("tester1").status == STATUS_ACTIVE
    login = client.post("/auth/login", json={"username": "tester1", "password": PASSWORD})
    assert login.status_code == 200 and login.json()["access_token"]


def test_wrong_code_is_rejected(client, sent):
    started = _start(client)
    wrong = "000000" if sent.last_code() != "000000" else "111111"
    reply = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": wrong})
    assert reply.status_code == 400
    assert reply.json()["detail"]["code"] == "invalid_code"
    assert _user("tester1").status == STATUS_PENDING


def test_code_must_be_exactly_six_digits(client, sent):
    started = _start(client)
    # Letters or nothing: refused by the schema. A wrong length can never equal the 6-digit code: `invalid_code`.
    for bad in ("12a456", "", "abcdef"):
        reply = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": bad})
        assert reply.status_code == 422, bad
    for bad in ("12345", "1234567"):
        reply = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": bad})
        assert reply.status_code == 400 and reply.json()["detail"]["code"] == "invalid_code", bad
    assert _user("tester1").status == STATUS_PENDING


def test_expired_code_is_rejected(client, sent):
    started = _start(client)
    code = sent.last_code()
    _shift_code_time("tester1", -(settings.OTP_TTL_MINUTES * 60 + 1))
    reply = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": code})
    assert reply.status_code == 400
    assert reply.json()["detail"]["code"] == "code_expired"


def test_used_code_cannot_be_reused(client, sent):
    started = _start(client)
    code = sent.last_code()
    assert client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": code}).status_code == 201
    again = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": code})
    assert again.status_code == 404
    assert again.json()["detail"]["code"] == "verification_not_found"


def test_signup_code_cannot_be_used_for_a_password_reset(client, sent):
    started = _start(client)
    code = sent.last_code()
    reply = client.post("/auth/verify-otp", json={"reset_id": started["pending_id"], "code": code})
    assert reply.status_code in (404, 422)
    assert _user("tester1").status == STATUS_PENDING


def test_code_from_another_signup_is_rejected(client, sent):
    first = _start(client, 1)
    _start(client, 2)
    first_code = re.search(r"\b(\d{6})\b", sent[0]["body"]).group(1)
    other_code = sent.last_code()  # the code emailed to tester2
    if other_code == first_code:
        return  # the two random codes happened to match (one in a million): nothing to test
    reply = client.post("/auth/register/verify", json={"pending_id": first["pending_id"], "code": other_code})
    assert reply.status_code == 400  # bound to tester1's email and pending id


def test_too_many_wrong_codes_lock_even_the_right_one(client, sent):
    started = _start(client)
    code = sent.last_code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(settings.OTP_MAX_ATTEMPTS - 1):
        assert client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": wrong}).status_code == 400
    locked = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": wrong})
    assert locked.status_code == 429 and locked.json()["detail"]["code"] == "otp_locked"
    still = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": code})
    assert still.status_code == 429


def test_parallel_verifications_activate_once(client, sent):
    started = _start(client)
    code = sent.last_code()
    barrier = threading.Barrier(4)
    results = []

    def attempt():
        barrier.wait()
        results.append(client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": code}).status_code)

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(201) == 1
    with database.SessionLocal() as db:
        assert len(db.scalars(select(User).where(User.username == "tester1")).all()) == 1


# --- duplicates -------------------------------------------------------------------------------------------


def test_duplicate_registration_of_an_active_account_is_refused(client, sent):
    started = _start(client)
    client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": sent.last_code()})
    limiter.reset()
    again = client.post("/auth/register", json=signup_body(1))
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "username_taken"
    other_name = client.post("/auth/register", json=signup_body(1, username="someoneelse"))
    assert other_name.status_code == 409 and other_name.json()["detail"]["code"] == "email_taken"


def test_registering_again_with_the_same_email_replaces_the_pending_signup(client, sent):
    first = _start(client)
    limiter.reset()  # past the per-address cooldown
    second = _start(client)
    assert first["pending_id"] != second["pending_id"]
    with database.SessionLocal() as db:
        assert len(db.scalars(select(User).where(User.email == "tester1@example.com")).all()) == 1


def test_register_again_inside_the_cooldown_is_refused(client, sent):
    _start(client)
    again = client.post("/auth/register", json=signup_body(1))
    assert again.status_code == 429
    assert again.json()["detail"]["code"] == "resend_too_soon"
    assert len(sent) == 1


# --- resend -----------------------------------------------------------------------------------------------


def test_resend_inside_the_cooldown_is_refused_with_seconds_left(client, sent):
    started = _start(client)
    reply = client.post("/auth/otp/resend", json={"id": started["pending_id"]})
    assert reply.status_code == 429
    detail = reply.json()["detail"]
    assert detail["code"] == "resend_too_soon"
    assert 1 <= detail["retry_after_seconds"] <= settings.OTP_RESEND_COOLDOWN_SECONDS
    assert reply.headers["Retry-After"] == str(detail["retry_after_seconds"])
    assert len(sent) == 1


def test_resend_after_the_cooldown_replaces_the_old_code(client, sent):
    started = _start(client)
    old_code = sent.last_code()
    _shift_code_time("tester1", -(settings.OTP_RESEND_COOLDOWN_SECONDS + 1))
    reply = client.post("/auth/otp/resend", json={"id": started["pending_id"]})
    assert reply.status_code == 200, reply.text
    assert len(sent) == 2
    new_code = sent.last_code()
    if new_code != old_code:
        old = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": old_code})
        assert old.status_code == 400  # superseded
    ok = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": new_code})
    assert ok.status_code == 201


def test_resend_is_capped_per_signup(client, sent):
    started = _start(client)
    for _ in range(settings.OTP_MAX_SENDS_PER_REQUEST - 1):
        _shift_code_time("tester1", -(settings.OTP_RESEND_COOLDOWN_SECONDS + 1))
        assert client.post("/auth/otp/resend", json={"id": started["pending_id"]}).status_code == 200
    _shift_code_time("tester1", -(settings.OTP_RESEND_COOLDOWN_SECONDS + 1))
    capped = client.post("/auth/otp/resend", json={"id": started["pending_id"]})
    assert capped.status_code == 429 and capped.json()["detail"]["code"] == "too_many_requests"
    assert len(sent) == settings.OTP_MAX_SENDS_PER_REQUEST


def test_parallel_resends_send_one_email(client, sent):
    started = _start(client)
    _shift_code_time("tester1", -(settings.OTP_RESEND_COOLDOWN_SECONDS + 1))
    barrier = threading.Barrier(3)
    results = []

    def attempt():
        barrier.wait()
        results.append(client.post("/auth/otp/resend", json={"id": started["pending_id"]}).status_code)

    threads = [threading.Thread(target=attempt) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(200) == 1
    assert len(sent) == 2  # the first email plus exactly one resend


def test_hourly_limit_per_email(client, sent, monkeypatch):
    clock = {"now": limiter.clock()}
    monkeypatch.setattr(limiter, "clock", lambda: clock["now"])
    for _ in range(settings.OTP_MAX_REQUESTS_PER_HOUR):
        assert client.post("/auth/register", json=signup_body(1)).status_code == 202
        clock["now"] += settings.OTP_RESEND_COOLDOWN_SECONDS + 1  # past the cooldown, inside the hour
    over = client.post("/auth/register", json=signup_body(1))
    assert over.status_code == 429 and over.json()["detail"]["code"] == "too_many_requests"
    assert len(sent) == settings.OTP_MAX_REQUESTS_PER_HOUR


def test_daily_cap_stops_all_codes(client, sent, monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_DAILY_CAP", 2)
    assert client.post("/auth/register", json=signup_body(1)).status_code == 202
    assert client.post("/auth/register", json=signup_body(2)).status_code == 202
    over = client.post("/auth/register", json=signup_body(3))
    assert over.status_code == 429 and over.json()["detail"]["code"] == "too_many_requests"
    assert len(sent) == 2


# --- provider failures ------------------------------------------------------------------------------------


def test_provider_refusal_is_reported_and_leaves_no_pending_signup(client, sent):
    sent.fail_with = EmailDeliveryError("auth", "HTTP 401 unauthorized")
    reply = client.post("/auth/register", json=signup_body(1))
    assert reply.status_code == 503
    assert reply.json()["detail"]["code"] == "email_not_sent"
    assert "pending_id" not in reply.json()
    assert _user("tester1") is None  # the username is free again


def test_failed_resend_keeps_the_previous_code_working(client, sent):
    started = _start(client)
    code = sent.last_code()
    _shift_code_time("tester1", -(settings.OTP_RESEND_COOLDOWN_SECONDS + 1))
    sent.fail_with = EmailDeliveryError("network", "timeout", temporary=True)
    reply = client.post("/auth/otp/resend", json={"id": started["pending_id"]})
    assert reply.status_code == 503 and reply.json()["detail"]["code"] == "email_not_sent"
    sent.fail_with = None
    ok = client.post("/auth/register/verify", json={"pending_id": started["pending_id"], "code": code})
    assert ok.status_code == 201
