"""DeviceRegistration: one Android phone that can be sent push notifications. One person can have several (Member 5).

The phone registers a UnifiedPush endpoint (a URL plus the two Web Push keys the push message is encrypted with).

A registration belongs to the PERSON, not to a sign-in. It stays across an idle sign-out, so a phone with the app closed
still hears about a payment. It goes when the app signs out on purpose, when the push service says the address is dead
(`is_active` becomes false), or when the phone has not been seen for DEVICE_RETENTION_DAYS (the clean-up job).
The endpoint is unique: a phone that changes hands moves to its new owner (device_service.py).
"""

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base, UTCDateTime, utcnow

PLATFORM_ANDROID = "android"
PROVIDER_UNIFIEDPUSH = "unifiedpush"


class DeviceRegistration(Base):
    __tablename__ = "device_registrations"
    __table_args__ = (UniqueConstraint("push_endpoint", name="uq_device_registrations_endpoint"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(10))  # always "android"
    provider: Mapped[str] = mapped_column(String(20))  # always "unifiedpush"

    push_endpoint: Mapped[str | None] = mapped_column(String(1000))  # the spec allows up to 1000 bytes
    public_key: Mapped[str | None] = mapped_column(String(255))  # base64url P-256 key the message is encrypted to
    auth_secret: Mapped[str | None] = mapped_column(String(255))  # base64url 16-byte Web Push auth secret

    is_active: Mapped[bool] = mapped_column(Boolean, default=True)  # false: the push service said this address is dead
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)  # moves on every launch
