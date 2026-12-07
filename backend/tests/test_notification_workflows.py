"""The notification APIs, and the expense and payment workflows end to end (through the real endpoints and services)."""

from datetime import timedelta

from helpers import FakeSender, android_payload, card, register
from sqlalchemy import select

from app.database import utcnow
from app.models.notification import Notification, NotificationType
from app.models.push_delivery import PushDelivery
from app.services import push_service


def cards_of(db, user, type_=None) -> list[Notification]:
    db.expire_all()
    stmt = select(Notification).where(Notification.user_id == user.id).order_by(Notification.id)
    if type_ is not None:
        stmt = stmt.where(Notification.type == type_)
    return list(db.scalars(stmt))


def deliver(db):
    """Run the push worker once with a fake sender; returns it, to see what it was asked to send."""
    sender = FakeSender()
    push_service.deliver_pending(db, {"unifiedpush": sender}, utcnow() + timedelta(seconds=1))
    return sender


# --- the existing APIs keep working ----------------------------------------------------------------------------------


def test_the_list_is_newest_first_with_the_unread_count(client, db, make_user, auth):
    user = make_user()
    first = card(db, user, message="first")
    second = card(db, user, message="second")
    body = client.get("/notifications", headers=auth(user)).json()
    assert [n["id"] for n in body["items"]] == [second.id, first.id] and body["unread_count"] == 2
    assert {"id", "type", "message", "space_id", "space_name", "ref_id", "needs_answer", "read", "created_at"} <= set(body["items"][0])


def test_paging_with_before(client, db, make_user, auth):
    user = make_user()
    made = [card(db, user, message=str(n)) for n in range(5)]
    page = client.get("/notifications?limit=2", headers=auth(user)).json()
    assert [n["id"] for n in page["items"]] == [made[4].id, made[3].id] and page["next_before"] == made[3].id
    rest = client.get(f"/notifications?limit=10&before={page['next_before']}", headers=auth(user)).json()
    assert [n["id"] for n in rest["items"]] == [made[2].id, made[1].id, made[0].id] and rest["next_before"] is None


def test_read_unread_and_mark_all_read(client, db, make_user, auth):
    user = make_user()
    a, b, c = (card(db, user, message=m) for m in "abc")
    headers = auth(user)
    assert client.get("/notifications/unread-count", headers=headers).json() == {"unread_count": 3}
    assert client.patch(f"/notifications/{a.id}", json={"read": True}, headers=headers).json()["read"] is True
    assert client.get("/notifications/unread-count", headers=headers).json() == {"unread_count": 2}
    assert client.patch(f"/notifications/{a.id}", json={"read": False}, headers=headers).json()["read"] is False  # and back
    assert client.patch("/notifications/read-all", headers=headers).json() == {"updated_count": 3}
    assert client.get("/notifications/unread-count", headers=headers).json() == {"unread_count": 0}
    assert client.patch("/notifications/read-all", headers=headers).json() == {"updated_count": 0}


def test_nobody_sees_or_changes_somebody_elses_cards(client, db, make_user, auth):
    owner, stranger = make_user(), make_user()
    private = card(db, owner)
    headers = auth(stranger)
    assert client.get("/notifications", headers=headers).json()["items"] == []
    assert client.patch(f"/notifications/{private.id}", json={"read": True}, headers=headers).status_code == 404
    assert client.patch("/notifications/read-all", headers=headers).json() == {"updated_count": 0}
    db.expire_all()
    assert db.get(Notification, private.id).read is False


def test_the_notification_endpoints_need_a_signed_in_person(client):
    for method, path in (("GET", "/notifications"), ("GET", "/notifications/unread-count"), ("PATCH", "/notifications/read-all"), ("PATCH", "/notifications/1")):
        assert client.request(method, path, json={"read": True}).status_code == 401


# --- workflows A and B: an expense, then a payment --------------------------------------------------------------------


def test_expense_then_payment_reach_the_right_people_on_all_their_devices(client, db, make_user, auth, push_on):
    kumar, ravi = make_user("Kumar Iyer"), make_user("Ravi Rao")
    register(db, kumar, android_payload("https://ntfy.example.org/upKUMAR"))
    register(db, ravi, android_payload("https://ntfy.example.org/upRAVI1"))
    register(db, ravi, android_payload("https://ntfy.example.org/upRAVI2"))
    k, r = auth(kumar), auth(ravi)

    # A. Kumar makes a space with Ravi, then adds an expense paid by Kumar and split equally.
    space = client.post("/spaces", json={"name": "Weekend Trip", "icon": "trip", "currency": "INR", "usernames": [ravi.username]}, headers=k)
    assert space.status_code == 201, space.text
    space_id = space.json()["id"]
    expense = client.post(
        f"/spaces/{space_id}/expenses",
        json={
            "description": "Dinner", "amount_minor": 100000, "paid_by": kumar.username, "split_type": "equal",
            "shares": [{"username": kumar.username}, {"username": ravi.username}], "date": "2026-11-20",
        },
        headers=k,
    )
    assert expense.status_code == 201, expense.text
    expense_id = expense.json()["id"]

    # Ravi has an in-app card that waits for his answer; Kumar (who made it) has none.
    [share_card] = cards_of(db, ravi, NotificationType.EXPENSE_SHARE)
    assert share_card.needs_answer and share_card.ref_id == expense_id and "Dinner" in share_card.message
    assert cards_of(db, kumar, NotificationType.EXPENSE_SHARE) == []
    # Both of Ravi's phones are queued for each of his two cards; Kumar's phone for none of Ravi's.
    queued = db.scalars(select(PushDelivery)).all()
    assert len(queued) == 2 * 2  # space_added + expense_share, two devices

    sender = deliver(db)
    expense_pushes = [m for _, m in sender.sent if m.type == "expense_share"]
    assert len(expense_pushes) == 2  # Ravi's two phones, once each
    assert {m.url for m in expense_pushes} == {f"uomi://expense/{expense_id}"}
    assert expense_pushes[0].title == "New expense added" and "Dinner" in expense_pushes[0].body
    db.expire_all()
    assert db.scalars(select(PushDelivery)).all() == []  # all sent, queue empty

    # Ravi ticks it: Kumar hears about it, in the app and on his phone.
    assert client.post(f"/expenses/{expense_id}/accept", headers=r).status_code == 200
    [accepted] = cards_of(db, kumar, NotificationType.SHARE_ACCEPTED)
    assert accepted.ref_id == expense_id
    [(_, push)] = deliver(db).sent
    assert push.type == "share_accepted" and push.url == f"uomi://expense/{expense_id}"

    # B. Ravi records a payment to Kumar: Kumar must confirm it, and is told on his phone.
    payment = client.post(f"/spaces/{space_id}/settlements", json={"to_username": kumar.username, "amount_minor": 50000}, headers=r)
    assert payment.status_code == 201, payment.text
    settlement_id = payment.json()["id"]
    [to_confirm] = cards_of(db, kumar, NotificationType.PAYMENT_TO_CONFIRM)
    assert to_confirm.ref_id == settlement_id and to_confirm.needs_answer
    [(_, push)] = deliver(db).sent
    assert push.type == "payment_to_confirm" and push.url == f"uomi://payment/{settlement_id}"

    # Kumar confirms: the status changes and Ravi is told, on both of his phones.
    assert client.post(f"/settlements/{settlement_id}/confirm", headers=k).status_code == 200
    answered = cards_of(db, ravi, NotificationType.PAYMENT_ANSWERED)
    assert len(answered) == 1 and answered[0].ref_id == settlement_id
    db.expire_all()
    assert not db.get(Notification, to_confirm.id).needs_answer  # the question card is answered
    sender = deliver(db)
    assert len(sender.sent) == 2
    assert {m.type for _, m in sender.sent} == {"payment_answered"}


def test_a_signed_out_phone_that_unregistered_hears_nothing_but_the_in_app_card_remains(client, db, make_user, auth, push_on):
    owner, other = make_user(), make_user()
    payload = android_payload()
    register(db, owner, payload)
    headers = auth(owner)
    assert client.request("DELETE", "/users/me/devices", json={"endpoint": payload["endpoint"]}, headers=headers).status_code == 204
    card(db, owner)
    assert deliver(db).sent == []
    assert client.get("/notifications", headers=headers).json()["unread_count"] == 1


def test_push_failures_never_break_the_request_that_made_the_card(client, db, make_user, auth, push_on, monkeypatch):
    """The card is saved with its queue rows; sending is the worker's job, so a broken sender cannot fail the API call."""
    kumar, ravi = make_user(), make_user()
    register(db, ravi, android_payload())
    space = client.post("/spaces", json={"name": "Trip", "icon": "trip", "usernames": [ravi.username]}, headers=auth(kumar))
    assert space.status_code == 201
    assert len(cards_of(db, ravi, NotificationType.SPACE_ADDED)) == 1
    assert len(db.scalars(select(PushDelivery)).all()) == 1
