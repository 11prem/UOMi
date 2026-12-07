"""The thing that actually sends a push: the Android sender (UnifiedPush). No Firebase anywhere.

`push_service.deliver_pending` hands each due push to the sender that matches the phone's provider and acts on the answer:
  SENT            done
  INVALID_DEVICE  the push service says this address is dead: stop sending to the phone
  RETRY           a temporary failure: try again later, up to PUSH_MAX_ATTEMPTS
  DROP            this push can never be sent (too large, malformed): give up on it, keep the phone

The real sender takes its transport as a parameter, so tests run it without a network and without real credentials.
Third-party libraries are imported when first used, so the API starts and the tests run without them installed.
"""

import enum
import json
import logging
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from app.config import settings
from app.models.device_registration import PROVIDER_UNIFIEDPUSH, DeviceRegistration
from app.utils.push_security import EndpointRefused, EndpointUnreachable, assert_endpoint_allowed

logger = logging.getLogger(__name__)

PUSH_TTL_SECONDS = 24 * 3600  # a push that could not be delivered for a day is no longer worth showing
SEND_TIMEOUT_SECONDS = 10


class PushResult(enum.Enum):
    SENT = "sent"
    INVALID_DEVICE = "invalid_device"
    RETRY = "retry"
    DROP = "drop"


@dataclass(frozen=True)
class PushMessage:
    """What one push says. `url` is the `uomi://` address a tap opens; `notification_id` 0 is a test push."""

    notification_id: int
    type: str
    title: str
    body: str
    url: str | None = None


class PushSender(Protocol):
    def send(self, device: DeviceRegistration, message: PushMessage) -> PushResult: ...


class ConsoleSender:
    """Development: writes the push to the server log instead of sending it. Production refuses this backend."""

    def send(self, device: DeviceRegistration, message: PushMessage) -> PushResult:
        # Only the end of the address: a UnifiedPush endpoint is a capability URL, anyone holding it can push to the phone.
        tail = (device.push_endpoint or "")[-6:]
        logger.warning("[push to %s device …%s] %s: %s %s", device.provider, tail, message.title, message.body, message.url or "")
        return PushResult.SENT


# --------------------------------------------------------------------------------------------------------------------
# Android: UnifiedPush = Web Push (RFC 8030 delivery, RFC 8291 encryption, RFC 8292 VAPID)
# --------------------------------------------------------------------------------------------------------------------


def unifiedpush_payload(message: PushMessage) -> str:
    """The JSON the Android module shows without waking the app: {id, title, body, url, type} (see modules/uomi-push)."""
    data: dict[str, Any] = {"id": message.notification_id, "title": message.title, "body": message.body, "type": message.type}
    if message.url:
        data["url"] = message.url
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def _no_redirect_session():
    """A requests session that never follows a redirect, so a push endpoint cannot bounce the server to another address."""
    import requests

    class NoRedirectSession(requests.Session):
        def request(self, *args, **kwargs):
            kwargs["allow_redirects"] = False
            return super().request(*args, **kwargs)

    return NoRedirectSession()


class UnifiedPushSender:
    """Sends with `pywebpush`, which encrypts the message to the phone's keys and signs the request with the VAPID key."""

    def __init__(
        self,
        vapid_private_key: str,
        vapid_subject: str,
        webpush: Callable[..., Any] | None = None,
        session_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._key = vapid_private_key
        self._subject = vapid_subject
        self._webpush = webpush
        self._session_factory = session_factory or _no_redirect_session

    def send(self, device: DeviceRegistration, message: PushMessage) -> PushResult:
        try:
            assert_endpoint_allowed(device.push_endpoint or "")
        except EndpointRefused:
            logger.warning("UnifiedPush endpoint of device %s is not an address the server may call; deactivating", device.id)
            return PushResult.INVALID_DEVICE
        except EndpointUnreachable:
            return PushResult.RETRY

        webpush = self._webpush
        if webpush is None:
            from pywebpush import webpush as real_webpush  # imported here: the dependency is only needed once push is live

            webpush = real_webpush
        try:
            response = webpush(
                subscription_info={"endpoint": device.push_endpoint, "keys": {"p256dh": device.public_key, "auth": device.auth_secret}},
                data=unifiedpush_payload(message),
                vapid_private_key=self._key,
                vapid_claims={"sub": self._subject},  # a fresh dict each time: pywebpush adds the audience and expiry to it
                ttl=PUSH_TTL_SECONDS,
                timeout=SEND_TIMEOUT_SECONDS,
                requests_session=self._session_factory(),
            )
        except Exception as error:  # noqa: BLE001 - pywebpush raises WebPushException, requests raises its own; classify below
            return self._classify(device, getattr(getattr(error, "response", None), "status_code", None), error)
        return self._classify(device, getattr(response, "status_code", 201), None)

    @staticmethod
    def _classify(device: DeviceRegistration, status: int | None, error: Exception | None) -> PushResult:
        if status is not None and 200 <= status < 300:
            return PushResult.SENT
        if status in (404, 410):  # RFC 8030: the subscription is gone (the user removed the app or the distributor)
            return PushResult.INVALID_DEVICE
        if status in (401, 403):  # the push server rejected our VAPID identity: a setup problem, so keep trying
            logger.error("Push server refused the VAPID key for device %s (HTTP %s)", device.id, status)
            return PushResult.RETRY
        if status is None or status == 429 or status >= 500:
            if error is not None:
                logger.warning("UnifiedPush send failed for device %s: %s", device.id, type(error).__name__)
            return PushResult.RETRY
        logger.warning("UnifiedPush send for device %s was refused with HTTP %s; giving up on this push", device.id, status)
        return PushResult.DROP  # 3xx (redirects are not followed), 400, 413 and the like: sending again cannot help


def vapid_public_key(private_key: str) -> str:
    """The public half of the VAPID key, in the form the Android app passes to the distributor (base64url, uncompressed)."""
    import base64

    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from py_vapid import Vapid

    vapid = Vapid.from_string(private_key=private_key)
    raw = vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


# --------------------------------------------------------------------------------------------------------------------
# Which senders exist
# --------------------------------------------------------------------------------------------------------------------

_cache: tuple[tuple, dict[str, PushSender]] | None = None  # built once, rebuilt only when the settings change


def get_senders() -> dict[str, PushSender]:
    """The senders PUSH_BACKEND and the keys allow, by provider. With no VAPID key there is no sender: pushes wait (until they
    expire) instead of failing. "console" stands in for the real sender in development."""
    global _cache
    if settings.PUSH_BACKEND == "console":
        return {PROVIDER_UNIFIEDPUSH: ConsoleSender()}
    key = (settings.VAPID_PRIVATE_KEY, settings.VAPID_SUBJECT)
    if _cache is None or _cache[0] != key:
        senders: dict[str, PushSender] = {}
        if settings.vapid_configured:
            senders[PROVIDER_UNIFIEDPUSH] = UnifiedPushSender(settings.VAPID_PRIVATE_KEY, settings.VAPID_SUBJECT)
        _cache = (key, senders)
    return _cache[1]
