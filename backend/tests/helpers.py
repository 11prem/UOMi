"""Small builders shared by the push tests."""

import base64
import os

from app.models.device_registration import DeviceRegistration
from app.models.notification import Notification, NotificationType
from app.schemas.device import DeviceIn
from app.services import device_service, notification_service
from app.services.push_senders import PushMessage, PushResult


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def android_payload(endpoint: str = "https://ntfy.example.org/upAAA111") -> dict:
    return {
        "platform": "android",
        "provider": "unifiedpush",
        "endpoint": endpoint,
        "pub_key": b64(b"\x04" + os.urandom(64)),
        "auth": b64(os.urandom(16)),
    }


def register(db, user, payload: dict) -> DeviceRegistration:
    return device_service.register_device(db, user, DeviceIn(**payload))


def card(db, user, type_=NotificationType.EXPENSE_SHARE, message="Kumar added ‘Dinner’ — your share is ₹500", **kw) -> Notification:
    """A saved card (committed), made the way the services make them."""
    kw.setdefault("ref_id", 12)
    kw.setdefault("space_id", None)
    made = notification_service.create_notification(db, user_id=user.id, type=type_, message=message, **kw)
    db.commit()
    return made


class FakeSender:
    """Records every push it is asked to send and answers with the results it was given (the last one repeats)."""

    def __init__(self, *results: PushResult) -> None:
        self.results = list(results) or [PushResult.SENT]
        self.sent: list[tuple[DeviceRegistration, PushMessage]] = []

    def send(self, device, message):
        self.sent.append((device.id, message))
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]
