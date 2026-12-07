"""Payment reminder scheduling and notification logic."""

import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.currencies import format_money
from app.database import utcnow
from app.models.expense import Expense
from app.models.expense_split import ExpenseShare, ShareStatus
from app.models.group import Space
from app.models.notification import NotificationType
from app.models.payment import Settlement, SettlementStatus
from app.models.reminder import Reminder, SettlementReminder
from app.models.user import User
from app.services.balance_service import viewer_pairs
from app.services.notification_service import create_notification

logger = logging.getLogger(__name__)

REMINDER_DAYS = (3, 5, 7, 10)
PAYMENT_REMINDER_DAYS = (1, 3, 7)  # days after a payment was recorded with no answer from the receiver


def process_due_reminders(db: Session, now: datetime | None = None) -> int:
    """Remind debtors of accepted shares whose pair still owes the payer, on days 3, 5, 7 and 10.

    Every due (share, day) gets a Reminder row so it never fires again, but each run sends at most
    one notification per (debtor, payer, space). Returns the number of notifications created.
    """
    current_time = now or utcnow()

    shares = db.execute(
        select(ExpenseShare, Expense)
        .join(Expense, Expense.id == ExpenseShare.expense_id)
        .where(
            ExpenseShare.status == ShareStatus.ACCEPTED,
            ExpenseShare.responded_at.is_not(None),
            ExpenseShare.user_id != Expense.paid_by,
        )
    ).all()

    sides: dict[tuple[int, int], dict[str, int]] = {}  # (space, debtor id) -> viewer_pairs, once per run
    notified: set[tuple[int, int, int]] = set()  # (debtor id, payer id, space) already sent this run
    users: dict[int, User] = {}  # people met this run
    created_count = 0

    try:
        for share, expense in shares:
            accepted_at = share.responded_at

            for reminder_day in REMINDER_DAYS:
                due_at = accepted_at + timedelta(days=reminder_day)

                if current_time < due_at:
                    continue

                already_sent = db.scalar(
                    select(Reminder.id).where(
                        Reminder.expense_share_id == share.id,
                        Reminder.reminder_day == reminder_day,
                    )
                )

                if already_sent is not None:
                    continue

                for user_id in (share.user_id, expense.paid_by):
                    if user_id not in users:
                        users[user_id] = db.get(User, user_id)
                debtor, payer = users[share.user_id], users[expense.paid_by]
                if debtor is None or payer is None:  # one odd row must not stop everyone else's reminders
                    logger.warning("Skipping reminder for share %s: a person is missing", share.id)
                    continue

                side_key = (expense.space_id, debtor.id)
                if side_key not in sides:
                    sides[side_key] = viewer_pairs(db, expense.space_id, debtor.username)

                # Negative: the debtor owes the payer, under the Space page's balance rules.
                owed = -sides[side_key].get(payer.username, 0)

                if owed <= 0:
                    continue

                db.add(
                    Reminder(
                        expense_share_id=share.id,
                        reminder_day=reminder_day,
                    )
                )

                pair = (debtor.id, payer.id, expense.space_id)
                if pair in notified:
                    continue
                notified.add(pair)

                space = db.get(Space, expense.space_id)
                payer_first_name = payer.name.split()[0]
                create_notification(
                    db,
                    user_id=debtor.id,
                    type=NotificationType.REMINDER,
                    message=(
                        f"You owe {payer_first_name} {format_money(owed, space.currency)}. "
                        f"{space.name} · tap to settle up"
                    ),
                    space_id=space.id,
                    space_name=space.name,
                    ref_id=None,
                    needs_answer=False,
                )
                # The person owed hears the same thing from the other side: it has not been paid yet.
                create_notification(
                    db,
                    user_id=payer.id,
                    type=NotificationType.OWED_REMINDER,
                    message=(
                        f"{debtor.name.split()[0]} still owes you {format_money(owed, space.currency)}. "
                        f"{space.name} · not received yet"
                    ),
                    space_id=space.id,
                    space_name=space.name,
                    ref_id=None,
                    needs_answer=False,
                )
                created_count += 1

        db.commit()
        return created_count

    except Exception:
        db.rollback()
        raise


def process_pending_payment_reminders(db: Session, now: datetime | None = None) -> int:
    """Nudge both people about a recorded payment the receiver has not answered, on days 1, 3 and 7.

    The receiver is asked to answer it, and the payer is told it is still waiting. Every due (payment, day) gets a
    SettlementReminder row so it never fires again; a job that was down for a while sends one pair of cards per payment,
    not one per missed day. Returns the number of payments that got cards.
    """
    current_time = now or utcnow()
    created_count = 0

    try:
        pending = db.scalars(select(Settlement).where(Settlement.status == SettlementStatus.PENDING)).all()

        for settlement in pending:
            sent_days = set(
                db.scalars(select(SettlementReminder.reminder_day).where(SettlementReminder.settlement_id == settlement.id))
            )
            due_days = [
                day
                for day in PAYMENT_REMINDER_DAYS
                if day not in sent_days and current_time >= settlement.created_at + timedelta(days=day)
            ]
            if not due_days:
                continue

            payer, payee = db.get(User, settlement.payer), db.get(User, settlement.payee)
            space = db.get(Space, settlement.space_id)
            if payer is None or payee is None or space is None:  # one odd row must not stop everyone else's reminders
                logger.warning("Skipping payment reminder for settlement %s: a person or the space is missing", settlement.id)
                continue

            for day in due_days:
                db.add(SettlementReminder(settlement_id=settlement.id, reminder_day=day))
            money = format_money(settlement.amount_minor, space.currency)

            create_notification(
                db,
                user_id=payee.id,
                type=NotificationType.PAYMENT_REMINDER,
                message=f"{payer.name.split()[0]}'s {money} payment is waiting for your answer",
                space_id=space.id,
                space_name=space.name,
                ref_id=settlement.id,
                needs_answer=False,
            )
            create_notification(
                db,
                user_id=payer.id,
                type=NotificationType.PAYMENT_REMINDER,
                message=f"{payee.name.split()[0]} has not confirmed your {money} payment yet",
                space_id=space.id,
                space_name=space.name,
                ref_id=settlement.id,
                needs_answer=False,
            )
            created_count += 1

        db.commit()
        return created_count

    except Exception:
        db.rollback()
        raise
