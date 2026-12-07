"""A background poll must not keep a session alive (dependencies.PASSIVE_HEADER, session_service touch=False)."""

from datetime import timedelta

import pytest
from fastapi import HTTPException

from app.config import settings
from app.database import utcnow
from app.models.user import User
from app.services import session_service

PASSIVE = {"X-UOMi-Passive": "1"}


def last_activity(db, user):
    db.expire_all()
    return db.get(User, user.id).last_activity_at


def age(db, user, minutes: float):
    """Pretend the person last did something `minutes` ago."""
    user = db.get(User, user.id)
    user.last_activity_at = utcnow() - timedelta(minutes=minutes)
    db.commit()
    return user.last_activity_at


def test_an_ordinary_request_counts_as_activity(client, db, make_user, auth):
    user = make_user()
    headers = auth(user)
    before = age(db, user, 10)
    assert client.get("/notifications/unread-count", headers=headers).status_code == 200
    assert last_activity(db, user) > before  # the clock moved to now


def test_a_passive_poll_is_answered_normally_but_does_not_move_the_clock(client, db, make_user, auth):
    user = make_user()
    headers = {**auth(user), **PASSIVE}
    before = age(db, user, 10)
    response = client.get("/notifications/unread-count", headers=headers)
    assert response.status_code == 200 and response.json() == {"unread_count": 0}
    assert last_activity(db, user) == before  # still "10 minutes ago": polling did not make the person active


def test_polling_forever_does_not_keep_an_idle_session_alive(client, db, make_user, auth):
    """The whole point: 30 minutes without the person doing anything ends the session, even though the app keeps polling."""
    user = make_user()
    headers = {**auth(user), **PASSIVE}
    age(db, user, settings.SESSION_IDLE_TIMEOUT_MINUTES - 1)
    for _ in range(5):  # polls during the last minute before the limit: all fine, none of them extends it
        assert client.get("/notifications/unread-count", headers=headers).status_code == 200
    age(db, user, settings.SESSION_IDLE_TIMEOUT_MINUTES + 1)  # the person still did nothing; the limit has passed
    response = client.get("/notifications/unread-count", headers=headers)
    assert response.status_code == 401 and response.json()["detail"]["code"] == "session_expired"
    assert "inactivity" in response.json()["detail"]["message"]
    db.expire_all()
    assert db.get(User, user.id).session_id is None  # the session really ended on the server


def test_an_ordinary_request_after_the_poll_still_keeps_the_session_alive(client, db, make_user, auth):
    user = make_user()
    ordinary = auth(user)
    passive = {**ordinary, **PASSIVE}
    age(db, user, settings.SESSION_IDLE_TIMEOUT_MINUTES - 1)
    client.get("/notifications/unread-count", headers=passive)  # a poll: does nothing for the clock
    client.get("/notifications", headers=ordinary)  # the person did something: the clock restarts
    assert (utcnow() - last_activity(db, user)).total_seconds() < 60


@pytest.mark.parametrize("value", ["0", "true", "yes", "", " 1", "2"])
def test_only_the_exact_value_one_marks_a_request_passive(client, db, make_user, auth, value):
    user = make_user()
    headers = {**auth(user), "X-UOMi-Passive": value}
    before = age(db, user, 10)
    assert client.get("/notifications/unread-count", headers=headers).status_code == 200
    assert last_activity(db, user) > before  # anything else is an ordinary request


def test_a_passive_request_is_still_refused_without_a_valid_sign_in(client):
    assert client.get("/notifications/unread-count", headers=PASSIVE).status_code == 401  # the header grants nothing
    assert client.get("/notifications/unread-count", headers={**PASSIVE, "Authorization": "Bearer nonsense"}).status_code == 401


def test_a_replaced_session_is_still_ended_for_a_passive_poll(client, db, make_user, auth):
    user = make_user()
    old = {**auth(user), **PASSIVE}
    auth(user)  # signing in somewhere else replaces the session
    response = client.get("/notifications/unread-count", headers=old)
    assert response.status_code == 401 and response.json()["detail"]["code"] == "session_expired"


def test_the_function_itself_checks_idleness_with_or_without_touching(db, make_user):
    user = make_user()
    pair = session_service.create_session(db, user)
    db.commit()
    username, session_id = user.username, user.session_id
    age(db, user, 5)
    before = last_activity(db, user)
    session_service.authenticate_session(db, username, session_id, touch=False)
    assert last_activity(db, user) == before
    session_service.authenticate_session(db, username, session_id)  # default: touches
    assert last_activity(db, user) > before
    age(db, user, settings.SESSION_IDLE_TIMEOUT_MINUTES + 5)
    with pytest.raises(HTTPException) as refused:
        session_service.authenticate_session(db, username, session_id, touch=False)
    assert refused.value.status_code == 401
    assert pair.access_token  # (the session was made by the app's own code, not by hand)


def test_the_web_build_may_send_the_header(client):
    reply = client.options(
        "/notifications/unread-count",
        headers={"Origin": "http://localhost:8081", "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization,x-uomi-passive"},
    )
    assert reply.status_code == 200 and "x-uomi-passive" in reply.headers["access-control-allow-headers"].lower()
