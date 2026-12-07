"""What only a real PostgreSQL can prove. Skipped on the default SQLite run; to run it see tests/conftest.py (UOMI_TEST_DATABASE_URL)."""

import threading
from datetime import timedelta
from pathlib import Path

import pytest
from helpers import FakeSender, android_payload, card, register
from sqlalchemy import inspect, select, text

from app import database
from app.database import SessionLocal, utcnow
from app.models.device_registration import DeviceRegistration
from app.models.notification import Notification, NotificationType
from app.models.push_delivery import PushDelivery
from app.models.user import User
from app.schemas.device import DeviceIn
from app.services import device_service, push_service
from app.services.reminder_scheduler import _lead, run_reminder_job
from app.services.retention_service import purge_expired
from tests_pg_support import make_due_debt

pytestmark = pytest.mark.skipif(database.engine.dialect.name != "postgresql", reason="needs PostgreSQL (UOMI_TEST_DATABASE_URL)")

NEW_TABLES = ("device_registrations", "push_deliveries", "settlement_reminders")
SQL_FILE = Path(__file__).resolve().parents[1] / "sql" / "push_tables_postgresql.sql"


def structure(tables):
    """Columns, keys and indexes of the given tables as PostgreSQL really has them, in a form two databases can be compared by."""
    insp = inspect(database.engine)
    out = {}
    for name in tables:
        out[name] = {
            "columns": [(c["name"], str(c["type"]), c["nullable"], bool(c.get("default"))) for c in insp.get_columns(name)],
            "primary_key": insp.get_pk_constraint(name)["constrained_columns"],
            "unique": sorted((u["name"], tuple(u["column_names"])) for u in insp.get_unique_constraints(name)),
            "foreign_keys": sorted(
                (tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]), f["options"].get("ondelete"))
                for f in insp.get_foreign_keys(name)
            ),
            "indexes": sorted((i["name"], tuple(i["column_names"]), bool(i["unique"])) for i in insp.get_indexes(name)),
        }
    return out


# --- the tables --------------------------------------------------------------------------------------------------------


def test_the_new_tables_exist_with_the_right_types(db):
    assert set(NEW_TABLES) <= set(inspect(database.engine).get_table_names())
    # PostgreSQL's own catalog, not SQLAlchemy's printing of a type (which shows a time-zone-aware timestamp as TIMESTAMP)
    rows = db.execute(
        text("select column_name, data_type, character_maximum_length from information_schema.columns where table_name = 'device_registrations'")
    ).all()
    columns = {name: (kind, length) for name, kind, length in rows}
    assert columns["id"][0] == "integer" and columns["user_id"][0] == "integer"  # users.id is an integer, so is the foreign key
    assert columns["created_at"][0] == columns["updated_at"][0] == columns["last_seen_at"][0] == "timestamp with time zone"
    assert columns["push_endpoint"] == ("character varying", 1000) and columns["is_active"][0] == "boolean"


def test_every_notification_type_can_be_stored_and_read_back_and_nothing_restricts_the_column(db, make_user):
    """The three new types need no change to the existing table: its type column is plain text with no CHECK constraint."""
    user = make_user()
    for kind in NotificationType:
        card(db, user, kind, message=kind.value)
    db.expire_all()
    assert {n.type for n in db.scalars(select(Notification))} == set(NotificationType)
    checks = db.execute(
        text("select conname, pg_get_constraintdef(oid) from pg_constraint where conrelid = 'notifications'::regclass and contype = 'c'")
    ).all()
    assert checks == []  # no CHECK constraint on notifications


def test_times_are_stored_with_their_time_zone_and_come_back_as_utc(db, make_user):
    user = make_user()
    device = register(db, user, android_payload())
    db.expire_all()
    seen = db.get(DeviceRegistration, device.id).last_seen_at
    assert seen.tzinfo is not None and seen.utcoffset() == timedelta(0)
    assert abs((utcnow() - seen).total_seconds()) < 60


def test_the_sql_script_makes_exactly_what_the_models_make_and_is_safe_to_run_twice(db):
    """backend/sql/push_tables_postgresql.sql: drop the three tables, run the script, compare with what create_all built."""
    expected = structure(NEW_TABLES)
    db.close()
    with database.engine.begin() as connection:
        connection.execute(text("drop table settlement_reminders, push_deliveries, device_registrations"))
    assert not set(NEW_TABLES) & set(inspect(database.engine).get_table_names())

    lines = [line for line in SQL_FILE.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("--")]
    statements = [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
    for _ in range(2):  # the second time changes nothing and raises nothing
        with database.engine.begin() as connection:
            for statement in statements:
                connection.exec_driver_sql(statement)
    assert structure(NEW_TABLES) == expected


# --- deleting things -------------------------------------------------------------------------------------------------


def test_deleting_cascades_from_the_user_to_the_devices_and_their_queued_pushes(db, make_user, push_on):
    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    assert db.scalar(select(PushDelivery.id)) is not None
    db.execute(text("delete from users where id = :id"), {"id": user.id})
    db.commit()
    for model in (DeviceRegistration, PushDelivery, Notification):
        assert db.scalar(select(model.id)) is None  # the database removed all of it


def test_deleting_a_card_or_a_device_removes_only_its_queued_pushes(db, make_user, push_on):
    user = make_user()
    keep = register(db, user, android_payload("https://ntfy.example.org/upKEEP"))
    drop = register(db, user, android_payload("https://ntfy.example.org/upDROP"))
    first = card(db, user)
    card(db, user, message="second")
    assert len(db.scalars(select(PushDelivery)).all()) == 4
    db.delete(db.get(Notification, first.id))
    db.commit()
    assert len(db.scalars(select(PushDelivery)).all()) == 2
    db.delete(db.get(DeviceRegistration, drop.id))
    db.commit()
    assert {d.device_registration_id for d in db.scalars(select(PushDelivery))} == {keep.id}


def test_the_database_refuses_a_second_registration_of_the_same_address(db, make_user):
    from sqlalchemy.exc import IntegrityError

    user = make_user()
    register(db, user, android_payload("https://ntfy.example.org/upSAME"))
    db.add(DeviceRegistration(user_id=user.id, platform="android", provider="unifiedpush", push_endpoint="https://ntfy.example.org/upSAME"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_the_clean_up_job_works_on_postgresql(db, make_user):
    user = make_user()
    stale = register(db, user, android_payload("https://ntfy.example.org/upOLD"))
    register(db, user, android_payload("https://ntfy.example.org/upNEW"))
    stale.last_seen_at = utcnow() - timedelta(days=400)
    db.commit()
    assert purge_expired(db)["devices"] == 1


# --- the scheduler's lock --------------------------------------------------------------------------------------------


def test_only_one_process_gets_to_run_a_reminder_job(db):
    """pg_try_advisory_xact_lock: while one process is inside the job, a second one is told to skip it."""
    with SessionLocal() as first, SessionLocal() as second:
        assert _lead(first, "payment_reminders") is True  # held until this transaction ends
        assert _lead(second, "payment_reminders") is False
        assert _lead(second, "pending_payment_reminders") is True  # a different job has its own lock
        first.commit()
        second.rollback()
        assert _lead(second, "payment_reminders") is True  # released at commit: the next run may go


def test_a_reminder_job_that_loses_the_lock_does_nothing_and_runs_normally_afterwards(db, make_user):
    payer, debtor = make_user("Kumar Iyer"), make_user("Ravi Rao")
    make_due_debt(db, payer, debtor)
    with SessionLocal() as other_process:
        assert _lead(other_process, "payment_reminders") is True  # another instance is running the job
        run_reminder_job()
        db.expire_all()
        assert db.scalar(select(Notification.id)) is None  # this instance skipped it
    run_reminder_job()  # the other instance finished
    db.expire_all()
    assert len(db.scalars(select(Notification)).all()) == 2  # the debtor's reminder and the payer's "still owes you"
    run_reminder_job()  # and a repeat sends nothing new
    db.expire_all()
    assert len(db.scalars(select(Notification)).all()) == 2


# --- the push worker -------------------------------------------------------------------------------------------------


def test_a_push_another_worker_is_sending_is_skipped_not_sent_twice(db, make_user, push_on):
    """FOR UPDATE SKIP LOCKED: the second worker leaves a row that the first one has locked."""
    user = make_user()
    register(db, user, android_payload())
    card(db, user)
    sender = FakeSender()
    with SessionLocal() as first:
        first.execute(select(PushDelivery).with_for_update())  # worker one has this push in hand
        stats = push_service.deliver_pending(db, {"unifiedpush": sender}, utcnow() + timedelta(seconds=1))
        assert stats["sent"] == 0 and sender.sent == []
        first.rollback()  # worker one gave up
    stats = push_service.deliver_pending(db, {"unifiedpush": sender}, utcnow() + timedelta(seconds=1))
    assert stats["sent"] == 1 and len(sender.sent) == 1


def test_two_workers_running_at_once_send_every_push_exactly_once(db, make_user, push_on):
    user = make_user()
    for n in range(3):
        register(db, user, android_payload(f"https://ntfy.example.org/up{n}"))
    for n in range(8):
        card(db, user, message=f"card {n}")
    assert len(db.scalars(select(PushDelivery)).all()) == 24

    sent, lock = [], threading.Lock()

    class SlowSender:
        def send(self, device, message):
            import time

            time.sleep(0.01)
            with lock:
                sent.append((device.id, message.notification_id))
            return push_service.PushResult.SENT

    errors = []

    def worker():
        try:
            with SessionLocal() as session:
                push_service.deliver_pending(session, {"unifiedpush": SlowSender()}, utcnow() + timedelta(seconds=1))
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert len(sent) == 24 and len(set(sent)) == 24  # none missed, none sent twice
    db.expire_all()
    assert db.scalars(select(PushDelivery)).all() == []


# --- registering at the same moment -----------------------------------------------------------------------------------


def test_the_same_phone_registering_from_several_requests_at_once_ends_as_one_row(db, make_user):
    user = make_user()
    payload = DeviceIn(**android_payload("https://ntfy.example.org/upRACE"))
    errors = []

    def attempt():
        try:
            with SessionLocal() as session:
                device_service.register_device(session, session.get(User, user.id), payload)
        except Exception as error:  # noqa: BLE001
            errors.append(error)

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    db.expire_all()
    assert len(db.scalars(select(DeviceRegistration)).all()) == 1
