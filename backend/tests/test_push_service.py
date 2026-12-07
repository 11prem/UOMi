"""The push queue and its worker: what gets queued, what gets sent, and what happens when sending fails."""

from datetime import timedelta

import pytest
from helpers import FakeSender, android_payload, card, register
from sqlalchemy import func, select

from app.config import settings
from app.database import utcnow
from app.models.device_registration import DeviceRegistration
from app.models.notification import Notification, NotificationType
from app.models.push_delivery import PushDelivery
from app.services import notification_service, push_service
from app.services.push_senders import PushResult
from app.services.retention_service import purge_expired


def count(db, model) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(model))


def later() -> object:
    return utcnow() + timedelta(seconds=1)


def senders(android=None):
    return {"unifiedpush": android or FakeSender()}


# --- queueing ---------------------------------------------------------------------------------------------------------


def test_every_active_device_gets_one_delivery(db, make_user, push_on):
    user = make_user()
    register(db, user, android_payload("https://ntfy.example.org/upA"))
    register(db, user, android_payload("https://ntfy.example.org/upB"))
    register(db, user, android_payload("https://ntfy.example.org/upC"))
    made = card(db, user)
    assert count(db, PushDelivery) == 3
    assert {d.notification_id for d in db.scalars(select(PushDelivery))} == {made.id}


def test_nothing_is_queued_when_push_is_off(db, make_user):
    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    assert count(db, Notification) == 1 and count(db, PushDelivery) == 0


def test_nothing_is_queued_for_a_person_with_no_device_or_for_someone_elses_device(db, make_user, push_on):
    mine, other = make_user(), make_user()
    register(db, other, android_payload())
    card(db, mine)
    assert count(db, PushDelivery) == 0  # the push goes only to the card owner's phones


def test_an_inactive_device_gets_nothing(db, make_user, push_on):
    user = make_user()
    device = register(db, user, android_payload())
    device.is_active = False
    db.commit()
    card(db, user)
    assert count(db, PushDelivery) == 0


def test_a_rolled_back_card_leaves_no_push_behind(db, make_user, push_on):
    user = make_user()
    register(db, user, android_payload())
    notification_service.create_notification(db, user_id=user.id, type=NotificationType.REMINDER, message="x")
    db.rollback()  # the request failed after the card was made
    assert count(db, Notification) == 0 and count(db, PushDelivery) == 0


# --- sending ----------------------------------------------------------------------------------------------------------


def test_a_sent_push_is_removed_from_the_queue(db, make_user, push_on):
    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    android = FakeSender(PushResult.SENT)
    stats = push_service.deliver_pending(db, senders(android=android), later())
    assert stats["sent"] == 1 and count(db, PushDelivery) == 0
    assert len(android.sent) == 1


def test_three_devices_of_one_person_all_receive_it(db, make_user, push_on):
    user = make_user()
    for payload in (android_payload("https://ntfy.example.org/upA"), android_payload("https://ntfy.example.org/upB"), android_payload("https://ntfy.example.org/upC")):
        register(db, user, payload)
    card(db, user)
    android = FakeSender()
    push_service.deliver_pending(db, senders(android=android), later())
    assert len(android.sent) == 3


def test_a_dead_address_deactivates_the_device_and_clears_its_queue(db, make_user, push_on):
    user = make_user()
    dead = register(db, user, android_payload("https://ntfy.example.org/upDEAD"))
    alive = register(db, user, android_payload("https://ntfy.example.org/upALIVE"))

    class OnlyTheDeadOneFails:
        def send(self, device, message):
            return PushResult.INVALID_DEVICE if device.id == dead.id else PushResult.SENT

    card(db, user)
    card(db, user, message="second")  # two queued for each device
    stats = push_service.deliver_pending(db, {"unifiedpush": OnlyTheDeadOneFails()}, later())
    db.expire_all()
    assert stats["invalid_devices"] >= 1
    assert db.get(DeviceRegistration, dead.id).is_active is False
    assert db.get(DeviceRegistration, alive.id).is_active is True
    assert not db.scalars(select(PushDelivery).where(PushDelivery.device_registration_id == dead.id)).all()
    card(db, user, message="third")  # a dead device is not queued for again
    assert not db.scalars(select(PushDelivery).where(PushDelivery.device_registration_id == dead.id)).all()


def test_a_temporary_failure_is_retried_with_a_growing_wait_then_given_up(db, make_user, push_on, monkeypatch):
    monkeypatch.setattr(settings, "PUSH_MAX_ATTEMPTS", 3)
    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    sender = senders(android=FakeSender(PushResult.RETRY))
    t0 = utcnow() + timedelta(seconds=1)

    push_service.deliver_pending(db, sender, t0)
    db.expire_all()
    row = db.scalar(select(PushDelivery))
    assert row.attempts == 1 and row.next_attempt_at == t0 + timedelta(seconds=30)

    assert push_service.deliver_pending(db, sender, t0 + timedelta(seconds=10))["retried"] == 0  # not due yet

    push_service.deliver_pending(db, sender, t0 + timedelta(seconds=31))
    db.expire_all()
    assert db.scalar(select(PushDelivery)).attempts == 2
    assert db.scalar(select(PushDelivery)).next_attempt_at == t0 + timedelta(seconds=31 + 60)

    stats = push_service.deliver_pending(db, sender, t0 + timedelta(seconds=200))
    assert stats["dropped"] == 1 and count(db, PushDelivery) == 0  # third failure: given up


def test_a_push_that_can_never_be_sent_is_dropped_but_the_device_stays(db, make_user, push_on):
    user = make_user()
    device = register(db, user, android_payload())
    card(db, user)
    stats = push_service.deliver_pending(db, senders(android=FakeSender(PushResult.DROP)), later())
    db.expire_all()
    assert stats["dropped"] == 1 and count(db, PushDelivery) == 0
    assert db.get(DeviceRegistration, device.id).is_active is True


def test_a_sender_that_crashes_counts_as_a_temporary_failure(db, make_user, push_on):
    class Boom:
        def send(self, device, message):
            raise RuntimeError("network on fire")

    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    stats = push_service.deliver_pending(db, {"unifiedpush": Boom()}, later())
    assert stats["retried"] == 1 and count(db, PushDelivery) == 1


def test_a_push_waits_while_there_is_no_sender_yet(db, make_user, push_on):
    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    stats = push_service.deliver_pending(db, {}, later())  # no VAPID key yet, so no sender
    assert stats["sent"] == 0 and stats["skipped"] == 1 and count(db, PushDelivery) == 1


def test_a_push_for_a_phone_that_changed_hands_is_dropped(db, make_user, push_on):
    first, second = make_user(), make_user()
    device = register(db, first, android_payload())
    card(db, first)
    device.user_id = second.id  # moved without going through register (belt and braces)
    db.commit()
    stats = push_service.deliver_pending(db, senders(), later())
    assert stats["dropped"] == 1 and stats["sent"] == 0


def test_pushes_older_than_a_day_expire(db, make_user, push_on):
    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    stats = push_service.deliver_pending(db, senders(), utcnow() + timedelta(days=2))
    assert stats["expired"] == 1 and stats["sent"] == 0 and count(db, PushDelivery) == 0


def test_a_push_is_not_sent_before_it_is_due(db, make_user, push_on):
    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    android = FakeSender()
    stats = push_service.deliver_pending(db, senders(android=android), utcnow() - timedelta(minutes=5))
    assert stats["sent"] == 0 and android.sent == []


# --- what a push says -------------------------------------------------------------------------------------------------

LINKS = [
    # type, ref_id, space_id, expected link  (the same table is checked against the app's targetOf)
    (NotificationType.EXPENSE_SHARE, 12, 3, "uomi://expense/12"),
    (NotificationType.SHARE_REJECTED, 12, 3, "uomi://expense/12"),
    (NotificationType.SHARE_ACCEPTED, 12, 3, "uomi://expense/12"),
    (NotificationType.PAYMENT_TO_CONFIRM, 7, 3, "uomi://payment/7"),
    (NotificationType.PAYMENT_ANSWERED, 7, 3, "uomi://payment/7"),
    (NotificationType.PAYMENT_REMINDER, 7, 3, "uomi://payment/7"),
    (NotificationType.REMINDER, None, 3, "uomi://space/3/settle"),
    (NotificationType.OWED_REMINDER, None, 3, "uomi://space/3"),
    (NotificationType.SPACE_ADDED, None, 3, "uomi://space/3"),
    (NotificationType.SPACE_DELETED, None, None, None),
    (NotificationType.SPACE_DELETED, None, 3, None),  # the space is gone, wherever the card still points
    (NotificationType.EXPENSE_SHARE, None, 3, "uomi://space/3"),  # an item that lost its id falls back to the space
    (NotificationType.PAYMENT_TO_CONFIRM, None, None, None),
    (NotificationType.REMINDER, None, None, None),
]


@pytest.mark.parametrize("type_,ref_id,space_id,expected", LINKS)
def test_deep_links(type_, ref_id, space_id, expected):
    assert push_service.deep_link(Notification(type=type_, ref_id=ref_id, space_id=space_id, message="m")) == expected


def test_every_notification_type_has_a_title():
    assert set(push_service.TITLES) == set(NotificationType)


def test_the_message_carries_title_text_and_link(db, make_user, push_on):
    user = make_user()
    made = card(db, user, NotificationType.PAYMENT_TO_CONFIRM, "Ravi paid you ₹500", ref_id=7, space_id=None)
    message = push_service.build_message(made)
    assert (message.title, message.body, message.url, message.type) == ("Payment to confirm", "Ravi paid you ₹500", "uomi://payment/7", "payment_to_confirm")
    assert message.notification_id == made.id


def test_the_lock_screen_can_hide_names_and_amounts(db, make_user, push_on, monkeypatch):
    monkeypatch.setattr(settings, "PUSH_SHOW_DETAILS", False)
    made = card(db, make_user(), NotificationType.PAYMENT_TO_CONFIRM, "Ravi paid you ₹500", ref_id=7)
    message = push_service.build_message(made)
    assert message.title == "UOMi" and message.body == "You have a new notification"
    assert "500" not in message.body and message.url == "uomi://payment/7"  # the link holds only an id


def test_a_very_long_text_is_cut(db, make_user, push_on):
    made = card(db, make_user(), message="x" * 5000)
    body = push_service.build_message(made).body
    assert len(body) == push_service.MAX_BODY_CHARS and body.endswith("…")


# --- the test push and the clean-up ----------------------------------------------------------------------------------


def test_a_test_push_goes_to_every_device_and_reports_each(db, make_user, push_on):
    user = make_user()
    register(db, user, android_payload("https://ntfy.example.org/upA"))
    register(db, user, android_payload("https://ntfy.example.org/upB"))
    results = push_service.send_test(db, user, {"unifiedpush": FakeSender(PushResult.SENT, PushResult.INVALID_DEVICE)})
    assert sorted(r for _, r in results) == ["invalid_device", "sent"]
    db.expire_all()
    assert count(db, Notification) == 0  # a test push makes no card


def test_the_clean_up_forgets_old_phones_and_long_dead_addresses(db, make_user, push_on):
    user = make_user()
    fresh = register(db, user, android_payload("https://ntfy.example.org/upFRESH"))
    stale = register(db, user, android_payload("https://ntfy.example.org/upSTALE"))
    dead = register(db, user, android_payload("https://ntfy.example.org/upDEAD"))
    stale.last_seen_at = utcnow() - timedelta(days=settings.DEVICE_RETENTION_DAYS + 1)
    dead.is_active = False
    dead.updated_at = utcnow() - timedelta(days=2)
    db.commit()
    removed = purge_expired(db)
    assert removed["devices"] == 2
    db.expire_all()
    assert [d.id for d in db.scalars(select(DeviceRegistration))] == [fresh.id]
