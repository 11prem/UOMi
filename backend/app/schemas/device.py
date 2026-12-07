"""Request/response shapes for registering a phone for push notifications (Member 5)."""

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MAX_ENDPOINT = 1000  # the UnifiedPush spec: an endpoint is at most 1000 bytes


def _b64url(value: str) -> str:
    """The same bytes in the form Web Push uses: URL-safe alphabet, no padding. Accepts either alphabet from the app."""
    value = value.strip().replace("+", "-").replace("/", "_").rstrip("=")
    if not _B64URL_RE.fullmatch(value):
        raise ValueError("must be base64 text")
    return value


class DeviceIn(BaseModel):
    """`PUT /users/me/devices`: the app says which phone this is and how to reach it. Call it on every launch.

    {"platform": "android", "provider": "unifiedpush", "endpoint": "https://...", "pub_key": "...", "auth": "..."}
    """

    model_config = ConfigDict(extra="forbid")

    platform: Literal["android"]
    provider: Literal["unifiedpush"]
    endpoint: str = Field(max_length=MAX_ENDPOINT)
    pub_key: str = Field(max_length=255)
    auth: str = Field(max_length=255)

    @model_validator(mode="after")
    def check_the_endpoint(self) -> "DeviceIn":
        if not (self.endpoint and self.pub_key and self.auth):
            raise ValueError("UnifiedPush needs endpoint, pub_key and auth")
        parts = urlsplit(self.endpoint)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("endpoint must be an https:// address")
        self.pub_key = _b64url(self.pub_key)
        self.auth = _b64url(self.auth)
        return self


class DeviceRemove(BaseModel):
    """`DELETE /users/me/devices` (sign-out, or notifications switched off): name the phone by its endpoint."""

    model_config = ConfigDict(extra="forbid")

    endpoint: str = Field(min_length=1, max_length=MAX_ENDPOINT)


class UnifiedPushConfig(BaseModel):
    available: bool  # the server can send to Android phones
    vapid_public_key: str | None  # the app hands this to the distributor when it registers


class PushConfig(BaseModel):
    """`GET /notifications/push-config`: whether to register at all, and what Android needs to register."""

    enabled: bool
    unifiedpush: UnifiedPushConfig


class PushTestResult(BaseModel):
    device_id: int
    platform: str
    provider: str
    result: Literal["sent", "invalid_device", "retry", "dropped", "not_configured"]


class PushTestResponse(BaseModel):
    devices: int  # how many active phones the person has
    results: list[PushTestResult]
