"""The real Android sender, run without a network and without real credentials.

The real `pywebpush` encrypts to a phone key pair made here, and the test decrypts it again.
"""

import json
import os
import socket
from types import SimpleNamespace

import pytest
from helpers import b64

from app.config import settings
from app.models.device_registration import DeviceRegistration
from app.services import push_senders
from app.services.push_senders import (
    ConsoleSender,
    PushMessage,
    PushResult,
    UnifiedPushSender,
    get_senders,
    unifiedpush_payload,
    vapid_public_key,
)

cryptography = pytest.importorskip("cryptography")
pytest.importorskip("pywebpush")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402

MESSAGE = PushMessage(notification_id=42, type="payment_to_confirm", title="Payment to confirm", body="Ravi paid you ₹500", url="uomi://payment/7")


def vapid_secret() -> str:
    return b64(ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value.to_bytes(32, "big"))


def phone_keys():
    """A phone's Web Push key pair and auth secret, as the Android connector would report them."""
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    return key, b64(public), b64(auth), auth


def android_device(public="x", auth="y", endpoint="https://ntfy.example.org/upAAA"):
    return DeviceRegistration(id=1, user_id=1, platform="android", provider="unifiedpush", push_endpoint=endpoint, public_key=public, auth_secret=auth, is_active=True)


class FakeSession:
    def __init__(self, status=201):
        self.status, self.calls = status, []

    def post(self, url, data=None, headers=None, timeout=None, **kwargs):
        self.calls.append(SimpleNamespace(url=url, data=data, headers={k.lower(): v for k, v in (headers or {}).items()}, timeout=timeout))
        return SimpleNamespace(status_code=self.status, text="", headers={}, content=b"", ok=self.status < 400)


def test_the_android_payload_is_the_json_the_native_module_shows():
    assert json.loads(unifiedpush_payload(MESSAGE)) == {"id": 42, "title": "Payment to confirm", "body": "Ravi paid you ₹500", "type": "payment_to_confirm", "url": "uomi://payment/7"}
    assert "url" not in json.loads(unifiedpush_payload(PushMessage(1, "reminder", "t", "b")))  # no link, no field


def test_a_message_is_encrypted_to_the_phones_keys_and_signed_with_the_vapid_key():
    import http_ece

    phone_private, public, auth, auth_raw = phone_keys()
    session = FakeSession(201)
    sender = UnifiedPushSender(vapid_secret(), "mailto:ops@example.test", session_factory=lambda: session)
    assert sender.send(android_device(public, auth), MESSAGE) is PushResult.SENT

    [call] = session.calls
    assert call.url == "https://ntfy.example.org/upAAA"
    assert call.headers["content-encoding"] == "aes128gcm"  # RFC 8291, which UnifiedPush Android spec 3.x requires
    assert call.headers["authorization"].startswith("vapid t=") and call.headers["ttl"] == str(push_senders.PUSH_TTL_SECONDS)
    assert 1 <= len(call.data) <= 4096  # the UnifiedPush size limit for the encrypted message
    assert call.timeout == push_senders.SEND_TIMEOUT_SECONDS
    plain = http_ece.decrypt(call.data, private_key=phone_private, auth_secret=auth_raw, version="aes128gcm")
    assert json.loads(plain) == json.loads(unifiedpush_payload(MESSAGE))  # only the phone holding the key can read it


@pytest.mark.parametrize(
    "status,expected",
    [
        (404, PushResult.INVALID_DEVICE),  # RFC 8030: the subscription is gone
        (410, PushResult.INVALID_DEVICE),
        (400, PushResult.DROP),
        (413, PushResult.DROP),  # too large: sending again cannot help
        (301, PushResult.DROP),  # redirects are never followed
        (401, PushResult.RETRY),  # our VAPID identity was refused: a setup problem
        (403, PushResult.RETRY),
        (429, PushResult.RETRY),
        (500, PushResult.RETRY),
        (503, PushResult.RETRY),
    ],
)
def test_what_the_push_server_says_decides_what_happens_next(status, expected):
    def fail(**kwargs):
        error = Exception("push server said no")
        error.response = SimpleNamespace(status_code=status)
        raise error

    assert UnifiedPushSender("k", "mailto:a@b.c", webpush=fail).send(android_device(), MESSAGE) is expected


def test_a_network_failure_is_a_temporary_failure():
    def fail(**kwargs):
        raise ConnectionError("no route")

    assert UnifiedPushSender("k", "mailto:a@b.c", webpush=fail).send(android_device(), MESSAGE) is PushResult.RETRY


def test_a_fresh_claims_dict_is_passed_each_time():
    seen = []
    sender = UnifiedPushSender("k", "mailto:a@b.c", webpush=lambda **kw: seen.append(kw["vapid_claims"]) or SimpleNamespace(status_code=201))
    sender.send(android_device(), MESSAGE)
    sender.send(android_device(), MESSAGE)
    assert seen[0] is not seen[1] and seen[0] == {"sub": "mailto:a@b.c"}  # pywebpush adds aud and exp to the dict it gets


def test_an_endpoint_that_now_points_inside_is_never_called(monkeypatch):
    called = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))])
    sender = UnifiedPushSender("k", "mailto:a@b.c", webpush=lambda **kw: called.append(kw))
    assert sender.send(android_device(), MESSAGE) is PushResult.INVALID_DEVICE and called == []


def test_a_host_that_cannot_be_looked_up_is_retried(monkeypatch):
    def nope(*a, **k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", nope)
    assert UnifiedPushSender("k", "mailto:a@b.c", webpush=lambda **kw: None).send(android_device(), MESSAGE) is PushResult.RETRY


def test_the_session_never_follows_redirects():
    session = push_senders._no_redirect_session()
    captured = {}
    session.send = lambda prepared, **kwargs: captured.update(kwargs) or SimpleNamespace(status_code=200, history=[], is_redirect=False, cookies={}, headers={}, url="", raw=None, close=lambda: None)
    try:
        session.post("https://ntfy.example.org/up", data=b"x")
    except Exception:  # noqa: BLE001 - the stub response is not a full Response; only the options sent matter here
        pass
    assert captured.get("allow_redirects") is False


def test_the_public_key_for_the_app_is_derived_from_the_private_one():
    secret = vapid_secret()
    public = vapid_public_key(secret)
    raw = __import__("base64").urlsafe_b64decode(public + "=" * (-len(public) % 4))
    assert len(raw) == 65 and raw[0] == 4  # an uncompressed P-256 point
    assert vapid_public_key(secret) == public


# --- which senders exist ----------------------------------------------------------------------------------------------


def test_console_stands_in_for_the_real_sender_in_development(monkeypatch):
    monkeypatch.setattr(settings, "PUSH_BACKEND", "console")
    senders = get_senders()
    assert set(senders) == {"unifiedpush"} and all(isinstance(s, ConsoleSender) for s in senders.values())


def test_a_live_backend_has_a_sender_only_when_the_vapid_key_is_set(monkeypatch):
    monkeypatch.setattr(settings, "PUSH_BACKEND", "live")
    assert get_senders() == {}
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", vapid_secret())
    monkeypatch.setattr(settings, "VAPID_SUBJECT", "mailto:ops@example.test")
    assert set(get_senders()) == {"unifiedpush"}
    assert get_senders() is get_senders()  # built once while the settings stay the same


def test_the_console_sender_never_prints_a_whole_endpoint(caplog):
    with caplog.at_level("WARNING"):
        ConsoleSender().send(android_device(endpoint="https://ntfy.example.org/upSECRETSECRET"), MESSAGE)
    assert "SECRETSECRET" not in caplog.text and "…" in caplog.text
