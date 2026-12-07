"""Background scheduler: the daily payment reminders, the push worker and the daily clean-up (each can be switched off)."""

import logging
import zlib
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.services.push_service import run_push_job
from app.services.reminder_service import process_due_reminders, process_pending_payment_reminders
from app.services.retention_service import run_retention_job

logger = logging.getLogger(__name__)
scheduler = BackgroundScheduler(timezone="UTC")


def _lead(db: Session, job_id: str) -> bool:
    """True when this process may run the job now. With several API processes (or instances) each one has its own
    scheduler; on PostgreSQL only the one that gets this advisory lock runs the job, the others skip it. The lock lasts
    until the job's transaction ends (the services commit when they finish), so two runs never overlap.
    SQLite has a single process, so it always runs. If the lock itself fails, run anyway: that is today's behaviour."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    try:
        return bool(db.scalar(select(func.pg_try_advisory_xact_lock(zlib.crc32(job_id.encode())))))
    except Exception:  # noqa: BLE001
        logger.exception("Could not take the advisory lock for job %s; running it anyway", job_id)
        db.rollback()
        return True


def run_reminder_job() -> None:
    """Run the payment reminder check using a fresh database session."""
    with SessionLocal() as db:
        if _lead(db, "payment_reminders"):
            process_due_reminders(db)


def run_pending_payment_job() -> None:
    """Nudge both people about recorded payments nobody has answered (its own job: one failing must not stop the other)."""
    with SessionLocal() as db:
        if _lead(db, "pending_payment_reminders"):
            process_pending_payment_reminders(db)


def _add(func, job_id: str, **every) -> None:
    """Run `func` now and then on an interval (hours=..., seconds=...), one run at a time, missed runs folded into one."""
    scheduler.add_job(
        func,
        trigger="interval",
        id=job_id,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(timezone.utc),
        **every,
    )


def _add_daily(func, job_id: str) -> None:
    _add(func, job_id, hours=24)


def start_scheduler() -> None:
    if scheduler.running:
        return

    if settings.REMINDERS_ENABLED:
        _add_daily(run_reminder_job, "payment_reminders")
        _add_daily(run_pending_payment_job, "pending_payment_reminders")
    if settings.PUSH_ENABLED:
        _add(run_push_job, "push_delivery", seconds=settings.PUSH_POLL_SECONDS)  # safe in every process: rows are locked per push
    if settings.RETENTION_ENABLED:
        _add_daily(run_retention_job, "data_retention")
    scheduler.start()


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
