"""Does the database the backend is configured for match what this code expects? READ-ONLY: it changes nothing.

Run it from the backend folder with the same settings the API uses (DATABASE_URL in the environment or in .env):

    python tools\\check_database.py

It reports, for every table the code knows:
  * the table is missing    -> fine: the API creates a missing table when it starts (`create_all`)
  * a column is missing     -> NOT fine: `create_all` never adds a column to a table that already exists, so the app would fail
  * a column has another kind of type (for example users.id is not an integer)
  * extra columns/tables    -> harmless, listed for information
It also shows whether an Alembic version table exists, and how many rows the main tables hold (counts only, never data).
The password is never printed. On PostgreSQL the whole session is set to READ ONLY, so even a bug here could not write.
"""

import datetime as dt
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import Enum, inspect, text  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

COUNTED = ("users", "spaces", "expenses", "settlements", "notifications", "reminders", "device_registrations", "push_deliveries", "settlement_reminders")


@dataclass
class Report:
    database: str = ""
    server: str = ""
    missing_tables: list[str] = field(default_factory=list)
    missing_columns: list[tuple[str, str]] = field(default_factory=list)  # (table, column)
    type_mismatches: list[tuple[str, str, str, str]] = field(default_factory=list)  # (table, column, expected, found)
    extra_columns: list[tuple[str, str]] = field(default_factory=list)
    extra_tables: list[str] = field(default_factory=list)
    alembic_version: str | None = None
    counts: dict[str, int] = field(default_factory=dict)
    check_constraints_on_notifications: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        """True when the API can run on this database as it is (new tables are created on start; a missing column is fatal)."""
        return not self.missing_columns and not self.type_mismatches


def _kind(column_type) -> str:
    """The Python kind a column holds, so INTEGER and BIGINT agree but INTEGER and UUID do not."""
    column_type = getattr(column_type, "impl_instance", column_type)  # look through a wrapper such as app.database.UTCDateTime
    if isinstance(column_type, Enum):
        return "str"  # stored as text (native_enum=False)
    try:
        python_type = column_type.python_type
    except NotImplementedError:
        return "unknown"
    if python_type in (dt.datetime,):
        return "datetime"
    return {int: "int", str: "str", bool: "bool", dt.date: "date", float: "float"}.get(python_type, python_type.__name__)


def inspect_database(engine: Engine, metadata) -> Report:
    report = Report(database=engine.url.render_as_string(hide_password=True))
    with engine.connect() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(text("SET TRANSACTION READ ONLY"))
            report.server = connection.execute(text("select version()")).scalar_one().split(",")[0]
        else:
            report.server = engine.dialect.name
        inspector = inspect(connection)
        present = set(inspector.get_table_names())
        expected = metadata.tables

        for name, table in sorted(expected.items()):
            if name not in present:
                report.missing_tables.append(name)
                continue
            found = {c["name"]: c for c in inspector.get_columns(name)}
            for column in table.columns:
                if column.name not in found:
                    report.missing_columns.append((name, column.name))
                    continue
                want, have = _kind(column.type), _kind(found[column.name]["type"])
                if "unknown" not in (want, have) and want != have:
                    report.type_mismatches.append((name, column.name, want, have))
            report.extra_columns += [(name, c) for c in sorted(set(found) - {c.name for c in table.columns})]
        report.extra_tables = sorted(present - set(expected) - {"alembic_version"})
        if "alembic_version" in present:
            report.alembic_version = ", ".join(row[0] for row in connection.execute(text("select version_num from alembic_version"))) or "(empty)"
        for name in COUNTED:
            if name in present:
                report.counts[name] = connection.execute(text(f'select count(*) from "{name}"')).scalar_one()
        if engine.dialect.name == "postgresql" and "notifications" in present:
            report.check_constraints_on_notifications = [
                row[0]
                for row in connection.execute(
                    text("select pg_get_constraintdef(oid) from pg_constraint where conrelid = 'notifications'::regclass and contype = 'c'")
                )
            ]
    return report


def render(report: Report) -> str:
    lines = [f"Database: {report.database}", f"Server:   {report.server}", ""]
    if report.missing_tables:
        lines.append(f"Tables the API will create when it starts ({len(report.missing_tables)}): {', '.join(report.missing_tables)}")
    if report.missing_columns:
        lines.append("PROBLEM - columns the code needs that the database does not have (create_all will NOT add them):")
        lines += [f"    {t}.{c}" for t, c in report.missing_columns]
    if report.type_mismatches:
        lines.append("PROBLEM - columns of a different kind than the code expects:")
        lines += [f"    {t}.{c}: code expects {want}, database has {have}" for t, c, want, have in report.type_mismatches]
    if report.extra_columns:
        lines.append(f"Columns only the database has (harmless): {', '.join(f'{t}.{c}' for t, c in report.extra_columns)}")
    if report.extra_tables:
        lines.append(f"Tables only the database has (harmless): {', '.join(report.extra_tables)}")
    lines.append(f"Alembic version table: {report.alembic_version if report.alembic_version is not None else 'none'}")
    if report.check_constraints_on_notifications:
        lines.append(f"CHECK constraints on notifications (a new card type may be refused): {report.check_constraints_on_notifications}")
    if report.counts:
        lines.append("Rows (counts only): " + ", ".join(f"{t}={n}" for t, n in report.counts.items()))
    lines += ["", "RESULT: " + ("OK - the API can run on this database as it is." if report.usable else "NOT OK - see the PROBLEM lines above; do not start the API on this database yet.")]
    return "\n".join(lines)


def main() -> int:
    import app.models  # noqa: F401  (registers every model)
    from app import database

    report = inspect_database(database.engine, database.Base.metadata)
    print(render(report))
    return 0 if report.usable else 1


if __name__ == "__main__":
    raise SystemExit(main())
