"""Notification endpoints: the Home page card and the Notifications page."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.dependencies import get_current_user
from app.models.user import User
from app.schemas.device import PushConfig, PushTestResponse, PushTestResult, UnifiedPushConfig
from app.schemas.notification import (
    MarkAllReadResponse,
    NotificationList,
    NotificationOut,
    NotificationUpdate,
    UnreadCount,
)
from app.services import notification_service, push_service
from app.services.notification_service import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.services.push_senders import get_senders, vapid_public_key
from app.utils.errors import api_error
from app.utils.rate_limit import HOUR, enforce
from app.utils.validators import MAX_ID

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationList)
def list_notifications(
    before: Annotated[int | None, Query(ge=1, le=MAX_ID, description="Id of the last card on the previous page")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> NotificationList:
    """Newest first. Use `next_before` from the response as `before` to load the next page."""
    return notification_service.list_notifications(db, current_user.id, before, limit)


@router.get("/push-config", response_model=PushConfig)
def push_config(current_user: User = Depends(get_current_user)) -> PushConfig:
    """Should this phone register for push at all, and what does Android need to do it. The app asks before it registers."""
    vapid = None
    if settings.PUSH_ENABLED and settings.vapid_configured:
        try:
            vapid = vapid_public_key(settings.VAPID_PRIVATE_KEY)
        except Exception:  # noqa: BLE001 - a bad key or a missing library: report "not available", never an error page
            logger.exception("VAPID_PRIVATE_KEY could not be turned into a public key")
    return PushConfig(
        enabled=settings.PUSH_ENABLED,
        unifiedpush=UnifiedPushConfig(available=vapid is not None, vapid_public_key=vapid),
    )


@router.post("/test", response_model=PushTestResponse)
def test_push(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> PushTestResponse:
    """Send a test push to every phone of the signed-in user, now, to see that delivery works. It makes no card."""
    if not settings.PUSH_ENABLED:
        raise api_error(409, "push_disabled", "Push notifications are switched off on this server.")
    enforce(
        f"push-test:user:{current_user.username}", 5, HOUR, message="You have sent a lot of test notifications. Please try again later."
    )
    results = push_service.send_test(db, current_user, get_senders())
    return PushTestResponse(
        devices=len(results),
        results=[PushTestResult(device_id=d.id, platform=d.platform, provider=d.provider, result=r) for d, r in results],
    )


# `/unread-count` and `/read-all` sit above `/{notification_id}` so the path parameter never swallows them.
@router.get("/unread-count", response_model=UnreadCount)
def unread_count(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UnreadCount:
    """How many cards the signed-in user has not read yet."""
    return UnreadCount(unread_count=notification_service.get_unread_count(db, current_user.id))


@router.patch("/read-all", response_model=MarkAllReadResponse)
def read_all_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MarkAllReadResponse:
    """Mark every card of the signed-in user read; `updated_count` is how many were unread."""
    return MarkAllReadResponse(updated_count=notification_service.mark_all_as_read(db, current_user.id))


@router.patch("/{notification_id}", response_model=NotificationOut)
def update_notification(
    notification_id: Annotated[int, Path(ge=1, le=MAX_ID)],
    data: NotificationUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> NotificationOut:
    """Mark a card read (or unread)."""
    return notification_service.set_read(db, current_user.id, notification_id, data.read)
