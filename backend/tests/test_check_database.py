"""The read-only database checker (tools/check_database.py)."""

import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from app import database

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_database import inspect_database, render  # noqa: E402


def check():
    return inspect_database(database.engine, database.Base.metadata)


def test_a_database_made_by_the_models_is_fine():
    report = check()
    assert report.usable and report.missing_tables == [] and report.missing_columns == [] and report.type_mismatches == []
    assert report.counts["users"] == 0 and "RESULT: OK" in render(report)


def test_missing_new_tables_are_not_a_problem_because_the_api_creates_them(db):
    db.close()
    with database.engine.begin() as connection:
        for table in ("settlement_reminders", "push_deliveries", "device_registrations"):
            connection.execute(text(f"drop table {table}"))
    report = check()
    assert sorted(report.missing_tables) == ["device_registrations", "push_deliveries", "settlement_reminders"]
    assert report.usable


def test_a_missing_column_is_a_problem_because_create_all_never_adds_one(db):
    db.close()
    with database.engine.begin() as connection:
        connection.execute(text("alter table notifications rename column read to is_read"))  # an older or different schema
    report = check()
    assert ("notifications", "read") in report.missing_columns and ("notifications", "is_read") in report.extra_columns
    assert not report.usable and "NOT OK" in render(report) and "notifications.read" in render(report)


@pytest.mark.skipif(database.engine.dialect.name != "postgresql", reason="needs PostgreSQL")
def test_a_column_of_another_kind_is_a_problem(db):
    db.close()
    with database.engine.begin() as connection:
        connection.execute(text("alter table device_registrations drop constraint device_registrations_user_id_fkey"))
        connection.execute(text("alter table device_registrations alter column user_id type text using user_id::text"))
    report = check()
    assert ("device_registrations", "user_id", "int", "str") in report.type_mismatches and not report.usable


def test_the_password_never_appears_in_the_report():
    report = check()
    assert "password" not in render(report).lower() or "***" in render(report)
    assert database.engine.url.password is None or database.engine.url.password not in render(report)


def test_the_checker_changes_nothing(db):
    before = db.execute(text("select count(*) from users")).scalar_one()
    check()
    assert db.execute(text("select count(*) from users")).scalar_one() == before
