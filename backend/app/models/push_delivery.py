"""PushDelivery: one push still to be sent, for one card and one device (Member 5).

A row is written in the same transaction as the card, so a card never exists without its pushes and a push is never
sent for a card that was rolled back. The worker (services/push_service.py `deliver_pending`) sends them outside any
request. A row is removed when its push was sent, was given up on, or no longer makes sense; it is kept, with a later
`next_attempt_at`, while sending is being retried.
"""

from datetime import datetime

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base, UTCDateTime, utcnow


class PushDelivery(Base):
    __tablename__ = "push_deliveries"
    __table_args__ = (
        UniqueConstraint("notification_id", "device_registration_id", name="uq_push_deliveries_card_device"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    notification_id: Mapped[int] = mapped_column(ForeignKey("notifications.id", ondelete="CASCADE"), index=True)
    device_registration_id: Mapped[int] = mapped_column(
        ForeignKey("device_registrations.id", ondelete="CASCADE"), index=True
    )
    attempts: Mapped[int] = mapped_column(default=0)  # failed tries so far
    next_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
