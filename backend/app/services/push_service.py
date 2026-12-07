"""Push notifications (Member 5): a queue written with every card, and a worker that sends from it.

How it fits together:
  * `enqueue` runs inside `notification_service.create_notification`, so every card (reminders included) also gets one
    `push_deliveries` row per active phone of its owner, in the SAME transaction as the card. A card that is rolled back
    leaves no push behind, and a push is never sent before its card is saved.
  * `deliver_pending` is the worker (run by the scheduler every PUSH_POLL_SECONDS). It sends outside any request, so a slow
    or failing push service never slows or fails the request that made the card.
  * The senders (push_senders.py) answer SENT, INVALID_DEVICE (the phone is deactivated), RETRY (tried again after 30 s,
    60 s, 2 min and so on, and given up on after PUSH_MAX_ATTEMPTS) or DROP.
  * Several workers may run at once: a row being sent is locked, and a second worker skips it (PostgreSQL SKIP LOCKED).
  * The text is the card's own, unless PUSH_SHOW_DETAILS is false and the lock screen shows no names or amounts.
"""

import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal, utcnow
from app.models.device_registration import DeviceRegistration
from app.models.notification import Notification, NotificationType
from app.models.push_delivery import PushDelivery
from app.models.user import User
from app.services.device_service import deactivate_device
from app.services.push_senders import PushMessage, PushResult, PushSender, get_senders

logger = logging.getLogger(__name__)

APP_SCHEME = "uomi"  # app.json "scheme"; expo-router turns uomi://expense/12 into the /expense/12 screen
BATCH = 100  # pushes handled per run, oldest first
RETRY_BASE_SECONDS = 30  # the first retry waits this long, then twice as long each time
MAX_AGE = timedelta(days=1)  # a push still unsent after this is dropped: a late payment reminder is worse than none
MAX_BODY_CHARS = 300  # far below both services' size limits; an expense description can be long
GENERIC_TITLE, GENERIC_BODY = "UOMi", "You have a new notification"

TITLES: dict[NotificationType, str] = {
    NotificationType.EXPENSE_SHARE: "New expense added",
    NotificationType.SHARE_REJECTED: "Share rejected",
    NotificationType.SHARE_ACCEPTED: "Share accepted",
    NotificationType.PAYMENT_TO_CONFIRM: "Payment to confirm",
    NotificationType.PAYMENT_ANSWERED: "Payment update",
    NotificationType.SPACE_ADDED: "Added to a space",
    NotificationType.SPACE_DELETED: "Space deleted",
    NotificationType.REMINDER: "Payment reminder",
    NotificationType.PAYMENT_REMINDER: "Payment reminder",
    NotificationType.OWED_REMINDER: "Payment reminder",
}


def deep_link(card: Notification) -> str | None:
    """The `uomi://` address a tap on this card's push opens. The same rules as `targetOf` in the app's notifications model;
    tests on both sides use the same table, so they cannot drift apart unnoticed."""
    kind = card.type
    if kind in (NotificationType.EXPENSE_SHARE, NotificationType.SHARE_REJECTED, NotificationType.SHARE_ACCEPTED):
        if card.ref_id:
            return f"{APP_SCHEME}://expense/{card.ref_id}"
    elif kind in (NotificationType.PAYMENT_TO_CONFIRM, NotificationType.PAYMENT_ANSWERED, NotificationType.PAYMENT_REMINDER):
        if card.ref_id:
            return f"{APP_SCHEME}://payment/{card.ref_id}"
    elif kind == NotificationType.REMINDER:  # a reminder opens Settle Up, not the space
        return f"{APP_SCHEME}://space/{card.space_id}/settle" if card.space_id else None
    elif kind == NotificationType.SPACE_DELETED:
        return None  # the space is gone
    return f"{APP_SCHEME}://space/{card.space_id}" if card.space_id else None


def build_message(card: Notification) -> PushMessage:
    kind = card.type.value if isinstance(card.type, NotificationType) else str(card.type)
    if settings.PUSH_SHOW_DETAILS:
        title, body = TITLES.get(card.type, GENERIC_TITLE), card.message
        if len(body) > MAX_BODY_CHARS:
            body = body[: MAX_BODY_CHARS - 1] + "…"
    else:
        title, body = GENERIC_TITLE, GENERIC_BODY  # the lock screen shows no names or amounts; the link holds only ids
    return PushMessage(notification_id=card.id, type=kind, title=title, body=body, url=deep_link(card))


def enqueue(db: Session, card: Notification) -> None:
    """Queue a push for each of the card owner's active phones. Does NOT commit: it is saved or dropped with the card."""
    if not settings.PUSH_ENABLED:
        return
    with db.no_autoflush:  # looking is not a reason to write half-built rows the caller is still assembling
        device_ids = db.scalars(
            select(DeviceRegistration.id).where(
                DeviceRegistration.user_id == card.user_id, DeviceRegistration.is_active.is_(True)
            )
        ).all()
    if not device_ids:
        return
    db.flush()  # gives the card its id
    for device_id in device_ids:
        db.add(PushDelivery(notification_id=card.id, device_registration_id=device_id))


def _send(sender: PushSender, device: DeviceRegistration, card: Notification) -> PushResult:
    """One push. Anything the sender raises counts as a temporary failure."""
    try:
        return sender.send(device, build_message(card))
    except Exception:  # noqa: BLE001 - a sender must never take the worker down
        logger.exception("Push sender failed for delivery of card %s", card.id)
        return PushResult.RETRY


def deliver_pending(db: Session, senders: dict[str, PushSender], now: datetime | None = None) -> dict[str, int]:
    """Send every push that is due (up to BATCH, oldest first). Commits after each push. Returns how many were sent,
    dropped, retried, skipped (no sender for that provider) and expired, and how many phones were deactivated."""
    now = now or utcnow()
    stats = {"sent": 0, "dropped": 0, "retried": 0, "skipped": 0, "expired": 0, "invalid_devices": 0}

    stats["expired"] = db.execute(delete(PushDelivery).where(PushDelivery.created_at <= now - MAX_AGE)).rowcount or 0
    db.commit()

    due = db.scalars(
        select(PushDelivery.id).where(PushDelivery.next_attempt_at <= now).order_by(PushDelivery.id).limit(BATCH)
    ).all()
    for delivery_id in due:
        row = db.execute(
            select(PushDelivery, DeviceRegistration, Notification)
            .join(DeviceRegistration, DeviceRegistration.id == PushDelivery.device_registration_id)
            .join(Notification, Notification.id == PushDelivery.notification_id)
            # Still due, and locked for this worker: if a second worker runs, it skips a push the first one is sending
            # (PostgreSQL: FOR UPDATE SKIP LOCKED) and a push the first one already answered (no longer due).
            .where(PushDelivery.id == delivery_id, PushDelivery.next_attempt_at <= now)
            .with_for_update(skip_locked=True, of=PushDelivery)
        ).first()
        if row is None:  # gone meanwhile: the phone signed out, the card was deleted, or another worker has it
            continue
        delivery, device, card = row

        if card.user_id != device.user_id or not device.is_active:
            db.delete(delivery)  # the phone changed hands, or its address is dead
            stats["dropped"] += 1
        elif (sender := senders.get(device.provider)) is None:
            db.rollback()  # no keys for this provider yet: leave the push for later, and release the lock
            stats["skipped"] += 1
            continue
        else:
            result = _send(sender, device, card)
            if result is PushResult.SENT:
                db.delete(delivery)
                stats["sent"] += 1
            elif result is PushResult.INVALID_DEVICE:
                deactivate_device(db, device.id)  # its queued pushes go with it
                stats["invalid_devices"] += 1
            elif result is PushResult.DROP:
                db.delete(delivery)
                stats["dropped"] += 1
            else:  # RETRY: 30 s, 60 s, 2 min ... then give up
                delivery.attempts += 1
                if delivery.attempts >= settings.PUSH_MAX_ATTEMPTS:
                    db.delete(delivery)
                    stats["dropped"] += 1
                else:
                    delivery.next_attempt_at = now + timedelta(seconds=RETRY_BASE_SECONDS * 2 ** (delivery.attempts - 1))
                    stats["retried"] += 1
        db.commit()
    return stats


def send_test(db: Session, user: User, senders: dict[str, PushSender]) -> list[tuple[DeviceRegistration, str]]:
    """A test push to each of the person's active phones, sent now (no card is made). Returns each phone and what happened."""
    devices = db.scalars(
        select(DeviceRegistration)
        .where(DeviceRegistration.user_id == user.id, DeviceRegistration.is_active.is_(True))
        .order_by(DeviceRegistration.id)
    ).all()
    message = PushMessage(
        notification_id=0, type="test", title="UOMi", body="Push notifications are working on this device.", url=None
    )
    results: list[tuple[DeviceRegistration, str]] = []
    for device in devices:
        sender = senders.get(device.provider)
        if sender is None:
            results.append((device, "not_configured"))
            continue
        try:
            outcome = sender.send(device, message)
        except Exception:  # noqa: BLE001
            logger.exception("Test push failed for device %s", device.id)
            outcome = PushResult.RETRY
        if outcome is PushResult.INVALID_DEVICE:
            deactivate_device(db, device.id)
        results.append((device, {PushResult.SENT: "sent", PushResult.INVALID_DEVICE: "invalid_device", PushResult.DROP: "dropped"}.get(outcome, "retry")))
    db.commit()
    return results


def run_push_job() -> None:
    """The scheduled run: a fresh session, and a log line only when something happened."""
    senders = get_senders()
    if not senders:
        return  # PUSH_BACKEND=live with no keys yet: nothing can be sent, so leave the queue alone
    with SessionLocal() as db:
        stats = deliver_pending(db, senders)
    if any(stats.values()):
        logger.info("Push worker: %s", ", ".join(f"{count} {what}" for what, count in stats.items() if count))
