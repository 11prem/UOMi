"""Shared test setup. Run from the backend folder:  python -m pytest tests -q

The environment is set BEFORE the app is imported. By default the tests use an in-memory SQLite database, so a test run
can never touch a real database even when a `.env` file or an exported DATABASE_URL exists on this machine.

To run the same tests on PostgreSQL, opt in explicitly with UOMI_TEST_DATABASE_URL:
    $env:UOMI_TEST_DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/uomi_test"
The tests DROP AND RE-CREATE EVERY TABLE of that database, so this refuses to run unless the database name ends in
"_test" and the server is on this machine (set UOMI_TEST_ALLOW_REMOTE=1 only for a throwaway server elsewhere).
It never reads DATABASE_URL, so your real database settings cannot be picked up by mistake.
"""

import itertools
import os
import secrets
import socket
import sys
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

TEST_DATABASE = os.environ.get("UOMI_TEST_DATABASE_URL", "").strip()
if TEST_DATABASE:
    _url = make_url(TEST_DATABASE)
    if not _url.drivername.startswith("postgresql"):
        raise pytest.UsageError("UOMI_TEST_DATABASE_URL must be a PostgreSQL URL (postgresql+psycopg://...).")
    if not (_url.database or "").endswith("_test"):
        raise pytest.UsageError(
            "UOMI_TEST_DATABASE_URL must name a database whose name ends in _test: the tests drop and re-create every table in it."
        )
    if _url.host not in ("localhost", "127.0.0.1", "::1") and os.environ.get("UOMI_TEST_ALLOW_REMOTE") != "1":
        raise pytest.UsageError("UOMI_TEST_DATABASE_URL must point at this machine (set UOMI_TEST_ALLOW_REMOTE=1 to allow another host).")

os.environ["SECRET_KEY"] = secrets.token_hex(32)
os.environ["DATABASE_URL"] = TEST_DATABASE or "sqlite://"  # SQLite: in memory, one shared connection (see database.make_engine)
os.environ["ENVIRONMENT"] = "test"
os.environ["REMINDERS_ENABLED"] = "false"  # no background threads in tests: the jobs are called directly
os.environ["RETENTION_ENABLED"] = "false"
os.environ["PUSH_ENABLED"] = "false"  # tests that need push switch it on with the `push_on` fixture
os.environ["PUSH_BACKEND"] = "console"
for name in ("VAPID_PRIVATE_KEY", "VAPID_SUBJECT"):
    os.environ[name] = ""  # a real key in the developer's environment must never be used by a test

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.dont_write_bytecode = True

from fastapi.testclient import TestClient  # noqa: E402

import app.models  # noqa: E402,F401
from app import database  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import session_service  # noqa: E402

if TEST_DATABASE:
    assert database.engine.url.database == make_url(TEST_DATABASE).database and database.engine.dialect.name == "postgresql"
else:
    assert str(database.engine.url) == "sqlite://", "tests must run on the in-memory database"

PUBLIC_ADDRESS = "93.184.216.34"
_counter = itertools.count(1)


@pytest.fixture(autouse=True)
def fresh_database():
    database.Base.metadata.drop_all(bind=database.engine)
    database.Base.metadata.create_all(bind=database.engine)
    yield


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    """Every host name resolves to a public address, so tests never need a network. Tests of the guard override this."""
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_ADDRESS, port or 443))]
    )


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def make_user(db):
    def make(name: str = "Asha Rao", username: str | None = None) -> User:
        number = next(_counter)
        user = User(
            username=username or f"user{number}",
            name=name,
            email=f"user{number}@example.test",
            phone=f"+9100000{number:05d}",
            password_hash="x",
        )
        db.add(user)
        db.commit()
        return user

    return make


@pytest.fixture
def auth(db):
    """The Authorization header of a real, fresh session for `user` (made by the app's own session code)."""

    def header(user: User) -> dict[str, str]:
        pair = session_service.create_session(db, user)
        db.commit()
        return {"Authorization": f"Bearer {pair.access_token}"}

    return header


@pytest.fixture
def client():
    with TestClient(fastapi_app) as test_client:
        yield test_client


@pytest.fixture
def push_on(monkeypatch):
    """Push switched on with the console backend (nothing leaves the machine)."""
    monkeypatch.setattr(settings, "PUSH_ENABLED", True)
    monkeypatch.setattr(settings, "PUSH_BACKEND", "console")
