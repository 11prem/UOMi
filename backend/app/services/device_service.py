"""Registering and removing the phones that get push notifications (Member 5).

The app calls `register_device` on every launch (it also refreshes `last_seen_at`) and `remove_device` when the person signs
out on purpose or switches notifications off. A phone belongs to the person, not to a sign-in, so it keeps receiving pushes
after an idle sign-out; see models/device_registration.py.
"""

import logging

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import utcnow
from app.models.device_registration import DeviceRegistration
from app.models.push_delivery import PushDelivery
from app.models.user import User
from app.schemas.device import DeviceIn
from app.utils.errors import api_error, field_error
from app.utils.push_security import EndpointRefused, EndpointUnreachable, assert_endpoint_allowed

logger = logging.getLogger(__name__)


def register_device(db: Session, user: User, data: DeviceIn) -> DeviceRegistration:
    """Save this phone as one of the person's. Calling it again for the same phone only refreshes it."""
    try:
        assert_endpoint_allowed(data.endpoint)
    except EndpointRefused as problem:
        raise field_error("endpoint", str(problem)) from None
    except EndpointUnreachable as problem:
        raise api_error(503, "endpoint_unreachable", str(problem)) from None
    try:
        return _register(db, user.id, data)
    except IntegrityError:  # two requests registered the same new phone at once: the other won, so update its row
        db.rollback()
        return _register(db, user.id, data)


def _register(db: Session, user_id: int, data: DeviceIn) -> DeviceRegistration:
    now = utcnow()
    device = db.scalar(select(DeviceRegistration).where(DeviceRegistration.push_endpoint == data.endpoint))

    if device is None:
        device = DeviceRegistration(user_id=user_id, created_at=now)
        db.add(device)
    elif device.user_id != user_id:
        # The phone changed hands: nothing queued for the old owner may reach it.
        db.execute(delete(PushDelivery).where(PushDelivery.device_registration_id == device.id))
        device.user_id = user_id

    device.platform = data.platform
    device.provider = data.provider
    device.push_endpoint = data.endpoint
    device.public_key = data.pub_key
    device.auth_secret = data.auth
    device.is_active = True  # registering again is how a phone comes back after its address was declared dead
    device.last_seen_at = now
    db.flush()

    mine = db.scalars(
        select(DeviceRegistration)
        .where(DeviceRegistration.user_id == user_id)
        .order_by(DeviceRegistration.last_seen_at.desc(), DeviceRegistration.id.desc())
    ).all()
    for extra in mine[settings.PUSH_MAX_DEVICES_PER_USER :]:  # keep the phones seen most recently
        db.delete(extra)
    db.commit()
    return device


def remove_device(db: Session, user: User, endpoint: str) -> int:
    """Forget this phone. Never an error: an unknown phone, or one that is somebody else's, changes nothing.

    Returns how many registrations were removed (the queued pushes for them go with them).
    """
    removed = db.execute(
        delete(DeviceRegistration).where(DeviceRegistration.user_id == user.id, DeviceRegistration.push_endpoint == endpoint)
    ).rowcount
    db.commit()
    return removed


def deactivate_device(db: Session, device_id: int) -> None:
    """The push service says this address is dead: stop sending to it. The row stays until the clean-up job, and the phone
    comes back by registering again. Its queued pushes are removed. Does not commit."""
    db.execute(delete(PushDelivery).where(PushDelivery.device_registration_id == device_id))
    device = db.get(DeviceRegistration, device_id)
    if device is not None:
        device.is_active = False
