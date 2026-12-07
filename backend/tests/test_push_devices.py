"""Registering and removing phones through the API, plus the push-config and test-push endpoints."""

import socket

import pytest
from helpers import FakeSender, android_payload, b64, card, register
from sqlalchemy import func, select

from app.config import settings
from app.models.device_registration import DeviceRegistration
from app.models.push_delivery import PushDelivery
from app.services.push_senders import PushResult


def devices(db) -> list[DeviceRegistration]:
    db.expire_all()
    return list(db.scalars(select(DeviceRegistration).order_by(DeviceRegistration.id)))


def put(client, headers, payload):
    return client.put("/users/me/devices", json=payload, headers=headers)


def delete(client, headers, payload):
    return client.request("DELETE", "/users/me/devices", json=payload, headers=headers)


# --- who may call -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path",
    [("PUT", "/users/me/devices"), ("DELETE", "/users/me/devices"), ("GET", "/notifications/push-config"), ("POST", "/notifications/test")],
)
def test_all_of_it_needs_a_signed_in_person(client, method, path):
    assert client.request(method, path, json={}).status_code == 401


# --- registering ------------------------------------------------------------------------------------------------------


def test_an_android_phone_registers(client, db, make_user, auth):
    user = make_user()
    payload = android_payload()
    assert put(client, auth(user), payload).status_code == 204
    [row] = devices(db)
    assert (row.user_id, row.platform, row.provider, row.is_active) == (user.id, "android", "unifiedpush", True)
    assert row.push_endpoint == payload["endpoint"] and row.public_key == payload["pub_key"] and row.auth_secret == payload["auth"]


def test_registering_the_same_phone_again_only_refreshes_it(client, db, make_user, auth):
    user = make_user()
    headers, payload = auth(user), android_payload()
    put(client, headers, payload)
    [first] = devices(db)
    seen = first.last_seen_at
    assert put(client, headers, payload).status_code == 204
    [again] = devices(db)
    assert again.id == first.id and again.last_seen_at >= seen


def test_a_person_can_have_several_phones(client, db, make_user, auth):
    user = make_user()
    headers = auth(user)
    for payload in (android_payload("https://ntfy.example.org/upA"), android_payload("https://ntfy.example.org/upB"), android_payload("https://ntfy.example.org/upC")):
        assert put(client, headers, payload).status_code == 204
    assert len(devices(db)) == 3


def test_the_oldest_phones_are_dropped_beyond_the_limit(client, db, make_user, auth, monkeypatch):
    monkeypatch.setattr(settings, "PUSH_MAX_DEVICES_PER_USER", 2)
    user = make_user()
    headers = auth(user)
    for n in range(3):
        put(client, headers, android_payload(f"https://ntfy.example.org/up{n}"))
    assert [d.push_endpoint for d in devices(db)] == ["https://ntfy.example.org/up1", "https://ntfy.example.org/up2"]


def test_standard_base64_keys_are_stored_in_the_url_safe_form(client, db, make_user, auth):
    payload = android_payload()
    payload["pub_key"] = "ab+/cd" + "A" * 80 + "=="  # the standard alphabet and padding, as some libraries report keys
    payload["auth"] = "xy+/zw=="
    assert put(client, auth(make_user()), payload).status_code == 204
    [row] = devices(db)
    assert row.public_key == "ab-_cd" + "A" * 80 and row.auth_secret == "xy-_zw"
    bad = android_payload("https://ntfy.example.org/upBAD")
    bad["auth"] = "xy==zw"  # padding in the middle is not base64 at all
    assert put(client, auth(make_user()), bad).status_code == 422


def test_a_phone_that_changes_hands_moves_to_its_new_owner_and_loses_the_old_owners_queue(client, db, make_user, auth, push_on):
    first, second = make_user(), make_user()
    payload = android_payload()
    put(client, auth(first), payload)
    card(db, first)
    assert db.scalar(select(func.count()).select_from(PushDelivery)) == 1
    put(client, auth(second), payload)
    [row] = devices(db)
    assert row.user_id == second.id
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(PushDelivery)) == 0  # nothing queued for the old owner can reach it


# --- registrations that must be refused -------------------------------------------------------------------------------

BAD = {
    "plain http endpoint": {**android_payload(), "endpoint": "http://ntfy.example.org/upA"},
    "endpoint with a password": {**android_payload(), "endpoint": "https://user:pw@ntfy.example.org/upA"},
    "endpoint missing": {k: v for k, v in android_payload().items() if k != "endpoint"},
    "keys missing": {k: v for k, v in android_payload().items() if k not in ("pub_key", "auth")},
    "a platform that is not android": {**android_payload(), "platform": "ios"},
    "a provider that is not unifiedpush": {**android_payload(), "provider": "apns"},
    "a token field": {**android_payload(), "token": "ab" * 32},
    "an environment field": {**android_payload(), "environment": "sandbox"},
    "unknown field": {**android_payload(), "extra": 1},
    "keys not base64": {**android_payload(), "auth": "not base64 !!"},
    "empty body": {},
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_malformed_registrations_are_refused_and_save_nothing(client, db, make_user, auth, name):
    response = put(client, auth(make_user()), BAD[name])
    assert response.status_code == 422, response.text
    assert devices(db) == []


def test_an_endpoint_pointing_at_an_internal_address_is_refused(client, db, make_user, auth, monkeypatch):
    for address in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.9", "::1"):
        monkeypatch.setattr(
            socket, "getaddrinfo", lambda host, port, *a, _a=address, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_a, port))]
        )
        response = put(client, auth(make_user()), android_payload())
        assert response.status_code == 422, address
        assert response.json()["detail"]["fields"][0]["field"] == "endpoint"
    assert devices(db) == []


def test_an_internal_address_is_allowed_only_on_purpose(client, db, make_user, auth, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))])
    monkeypatch.setattr(settings, "PUSH_ALLOW_PRIVATE_ENDPOINTS", True)
    assert put(client, auth(make_user()), android_payload()).status_code == 204


def test_a_host_that_cannot_be_found_is_a_temporary_error(client, db, make_user, auth, monkeypatch):
    def nope(*a, **k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", nope)
    response = put(client, auth(make_user()), android_payload())
    assert response.status_code == 503 and response.json()["detail"]["code"] == "endpoint_unreachable"


# --- removing ---------------------------------------------------------------------------------------------------------


def test_a_phone_is_removed_by_its_endpoint(client, db, make_user, auth, push_on):
    user = make_user()
    headers = auth(user)
    first, second = android_payload("https://ntfy.example.org/upA"), android_payload("https://ntfy.example.org/upB")
    put(client, headers, first)
    put(client, headers, second)
    card(db, user)
    assert delete(client, headers, {"endpoint": first["endpoint"]}).status_code == 204
    assert [d.push_endpoint for d in devices(db)] == [second["endpoint"]]
    assert delete(client, headers, {"endpoint": second["endpoint"]}).status_code == 204
    assert devices(db) == []
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(PushDelivery)) == 0  # the queued pushes went with the phones


def test_nobody_can_remove_somebody_elses_phone(client, db, make_user, auth):
    owner, stranger = make_user(), make_user()
    payload = android_payload()
    put(client, auth(owner), payload)
    assert delete(client, auth(stranger), {"endpoint": payload["endpoint"]}).status_code == 204  # never an error, never an effect
    assert len(devices(db)) == 1


def test_removing_an_unknown_phone_is_not_an_error(client, make_user, auth):
    assert delete(client, auth(make_user()), {"endpoint": "https://ntfy.example.org/upNOPE"}).status_code == 204


def test_removing_needs_to_name_a_phone(client, make_user, auth):
    assert delete(client, auth(make_user()), {}).status_code == 422


# --- push-config ------------------------------------------------------------------------------------------------------


def test_push_config_when_switched_off(client, make_user, auth):
    body = client.get("/notifications/push-config", headers=auth(make_user())).json()
    assert body == {"enabled": False, "unifiedpush": {"available": False, "vapid_public_key": None}}


def test_push_config_hands_android_its_public_key(client, make_user, auth, push_on, monkeypatch):
    pytest.importorskip("cryptography")  # the push libraries are installed with requirements.txt once push goes live
    pytest.importorskip("py_vapid")
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    monkeypatch.setattr(settings, "PUSH_BACKEND", "live")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", b64(key.private_numbers().private_value.to_bytes(32, "big")))
    monkeypatch.setattr(settings, "VAPID_SUBJECT", "mailto:ops@example.test")
    body = client.get("/notifications/push-config", headers=auth(make_user())).json()
    assert body["enabled"] is True and body["unifiedpush"]["available"] is True
    assert len(body["unifiedpush"]["vapid_public_key"]) == 87  # 65 bytes, base64url without padding
    assert "VAPID_PRIVATE" not in str(body) and settings.VAPID_PRIVATE_KEY not in str(body)


def test_a_broken_vapid_key_reports_unavailable_instead_of_failing(client, make_user, auth, push_on, monkeypatch):
    monkeypatch.setattr(settings, "PUSH_BACKEND", "live")
    monkeypatch.setattr(settings, "VAPID_PRIVATE_KEY", "this is not a key")
    monkeypatch.setattr(settings, "VAPID_SUBJECT", "mailto:ops@example.test")
    response = client.get("/notifications/push-config", headers=auth(make_user()))
    assert response.status_code == 200 and response.json()["unifiedpush"]["available"] is False


# --- the test push ----------------------------------------------------------------------------------------------------


def test_the_test_push_is_refused_while_push_is_off(client, make_user, auth):
    response = client.post("/notifications/test", headers=auth(make_user()))
    assert response.status_code == 409 and response.json()["detail"]["code"] == "push_disabled"


def test_the_test_push_reaches_only_my_phones(client, db, make_user, auth, push_on):
    mine, other = make_user(), make_user()
    register(db, mine, android_payload("https://ntfy.example.org/upMINE1"))
    register(db, mine, android_payload("https://ntfy.example.org/upMINE2"))
    register(db, other, android_payload("https://ntfy.example.org/upOTHER"))
    body = client.post("/notifications/test", headers=auth(mine)).json()
    assert body["devices"] == 2 and [r["provider"] for r in body["results"]] == ["unifiedpush", "unifiedpush"]
    assert {r["result"] for r in body["results"]} == {"sent"}  # the console backend "sends" everything


def test_the_test_push_deactivates_a_dead_phone_and_is_rate_limited(client, db, make_user, auth, push_on, monkeypatch):
    user = make_user()
    device = register(db, user, android_payload())
    monkeypatch.setattr(
        "app.routers.notifications.get_senders", lambda: {"unifiedpush": FakeSender(PushResult.INVALID_DEVICE)}
    )
    headers = auth(user)
    first = client.post("/notifications/test", headers=headers).json()
    assert first["results"][0]["result"] == "invalid_device"
    db.expire_all()
    assert db.get(DeviceRegistration, device.id).is_active is False
    for _ in range(4):
        assert client.post("/notifications/test", headers=headers).status_code == 200
    assert client.post("/notifications/test", headers=headers).status_code == 429  # the sixth in the hour


def test_the_test_push_says_so_when_there_is_no_vapid_key(client, db, make_user, auth, push_on, monkeypatch):
    user = make_user()
    register(db, user, android_payload())
    monkeypatch.setattr(settings, "PUSH_BACKEND", "live")  # live, with no keys at all
    body = client.post("/notifications/test", headers=auth(user)).json()
    assert body["results"][0]["result"] == "not_configured"
