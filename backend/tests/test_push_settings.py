"""The production start-up checks for the push settings, and that push is off unless it is switched on."""

import secrets

from app.config import Settings


def production(**overrides) -> Settings:
    base = dict(
        SECRET_KEY=secrets.token_hex(32), OTP_HMAC_KEY=secrets.token_hex(32), ENVIRONMENT="production", DEBUG=False,
        EMAIL_BACKEND="smtp", SMTP_HOST="smtp.example.test", SMTP_FROM="UOMi <no-reply@example.test>", CORS_ORIGINS=[],
    )
    return Settings(_env_file=None, **{**base, **overrides})


def test_push_is_off_by_default_so_an_existing_server_starts_as_before():
    assert Settings(_env_file=None, SECRET_KEY=secrets.token_hex(32)).PUSH_ENABLED is False


def test_a_production_server_with_push_off_has_no_push_problems():
    assert production().production_problems() == []


def test_production_refuses_push_with_the_console_backend():
    problems = production(PUSH_ENABLED=True, PUSH_BACKEND="console").production_problems()
    assert len(problems) == 1 and "PUSH_BACKEND is 'console'" in problems[0]


def test_production_refuses_live_push_with_no_vapid_key():
    problems = production(PUSH_ENABLED=True, PUSH_BACKEND="live").production_problems()
    assert len(problems) == 1 and "no VAPID key" in problems[0]


def test_production_accepts_live_push_with_a_vapid_key():
    assert production(PUSH_ENABLED=True, PUSH_BACKEND="live", VAPID_PRIVATE_KEY="k", VAPID_SUBJECT="mailto:ops@example.test").production_problems() == []


def test_a_half_configured_vapid_key_does_not_count():
    assert not Settings(_env_file=None, SECRET_KEY=secrets.token_hex(32), VAPID_PRIVATE_KEY="k").vapid_configured  # no subject


def test_production_refuses_private_push_endpoints():
    problems = production(PUSH_ENABLED=True, PUSH_BACKEND="live", VAPID_PRIVATE_KEY="k", VAPID_SUBJECT="mailto:o@e.test", PUSH_ALLOW_PRIVATE_ENDPOINTS=True).production_problems()
    assert len(problems) == 1 and "PUSH_ALLOW_PRIVATE_ENDPOINTS" in problems[0]
