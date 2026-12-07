"""Payment reminders: who is reminded, when, how often, and who is never reminded."""

from datetime import date, timedelta

import pytest
from helpers import android_payload, register
from sqlalchemy import func, select

from app.database import SessionLocal, utcnow
from app.models.expense import Expense, SplitType
from app.models.expense_split import ExpenseShare, ShareStatus
from app.models.group import Space
from app.models.group_member import SpaceMember
from app.models.notification import Notification, NotificationType
from app.models.payment import Settlement, SettlementStatus
from app.models.push_delivery import PushDelivery
from app.models.reminder import Reminder, SettlementReminder
from app.services.reminder_scheduler import _lead
from app.services.reminder_service import process_due_reminders, process_pending_payment_reminders


def make_space(db, owner, *members):
    space = Space(name="Weekend Trip", icon="trip", currency="INR", created_by=owner.id)
    db.add(space)
    db.flush()
    for position, user in enumerate((owner, *members), start=1):
        db.add(SpaceMember(space_id=space.id, user_id=user.id, position=position))
    db.flush()
    return space


def make_debt(db, space, payer, debtor, *, accepted_days_ago=4, status=ShareStatus.ACCEPTED, amount=100000):
    """`payer` paid `amount` and split it equally with `debtor`, who answered `accepted_days_ago` days ago."""
    now = utcnow()
    expense = Expense(
        space_id=space.id, paid_by=payer.id, created_by=payer.id, description="Dinner", amount_minor=amount,
        split_type=SplitType.EQUAL, date=date.today(),
    )
    db.add(expense)
    db.flush()
    db.add(ExpenseShare(expense_id=expense.id, user_id=payer.id, amount_minor=amount // 2, status=ShareStatus.ACCEPTED, responded_at=now))
    share = ExpenseShare(
        expense_id=expense.id, user_id=debtor.id, amount_minor=amount // 2, status=status,
        responded_at=None if status == ShareStatus.PENDING else now - timedelta(days=accepted_days_ago),
    )
    db.add(share)
    db.commit()
    return expense, share


def pay(db, space, payer, payee, amount, status=SettlementStatus.CONFIRMED, days_ago=0):
    settlement = Settlement(space_id=space.id, payer=payer.id, payee=payee.id, amount_minor=amount, status=status, created_at=utcnow() - timedelta(days=days_ago))
    db.add(settlement)
    db.commit()
    return settlement


def cards(db, user, type_):
    db.expire_all()
    return list(db.scalars(select(Notification).where(Notification.user_id == user.id, Notification.type == type_).order_by(Notification.id)))


def total(db, model) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(model))


@pytest.fixture
def pair(db, make_user):
    payer, debtor = make_user("Kumar Iyer"), make_user("Ravi Rao")
    return payer, debtor, make_space(db, payer, debtor)


# --- unpaid expenses: days 3, 5, 7 and 10 ----------------------------------------------------------------------------


def test_nobody_is_reminded_before_day_three(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=2)
    assert process_due_reminders(db) == 0
    assert total(db, Notification) == 0 and total(db, Reminder) == 0


def test_on_day_three_the_debtor_is_reminded_and_the_person_owed_is_told(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=3, amount=100000)
    assert process_due_reminders(db) == 1
    [to_debtor] = cards(db, debtor, NotificationType.REMINDER)
    [to_payer] = cards(db, payer, NotificationType.OWED_REMINDER)
    assert "You owe Kumar" in to_debtor.message and "500" in to_debtor.message and to_debtor.space_id == space.id
    assert "Ravi still owes you" in to_payer.message and "500" in to_payer.message
    assert not to_debtor.needs_answer and not to_payer.needs_answer
    assert [r.reminder_day for r in db.scalars(select(Reminder))] == [3]
    assert cards(db, debtor, NotificationType.OWED_REMINDER) == [] and cards(db, payer, NotificationType.REMINDER) == []


def test_running_it_again_never_repeats_a_reminder(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=4)
    process_due_reminders(db)
    assert process_due_reminders(db) == 0
    assert total(db, Notification) == 2 and total(db, Reminder) == 1


def test_a_backend_restart_never_repeats_a_reminder(db, pair):
    """A restart is a new process with new sessions; what was sent is remembered in the database, not in memory."""
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=4)
    process_due_reminders(db)
    with SessionLocal() as after_restart:
        assert process_due_reminders(after_restart) == 0
    assert total(db, Notification) == 2


def test_each_later_day_sends_one_new_reminder_and_never_an_old_one_again(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=4)
    process_due_reminders(db)
    assert process_due_reminders(db, utcnow() + timedelta(days=1, hours=1)) == 1  # day 5
    assert process_due_reminders(db, utcnow() + timedelta(days=3, hours=1)) == 1  # day 7
    assert process_due_reminders(db, utcnow() + timedelta(days=6, hours=1)) == 1  # day 10
    assert process_due_reminders(db, utcnow() + timedelta(days=30)) == 0  # nothing after day 10
    assert sorted(r.reminder_day for r in db.scalars(select(Reminder))) == [3, 5, 7, 10]
    assert len(cards(db, debtor, NotificationType.REMINDER)) == 4


def test_days_missed_while_the_server_was_down_become_one_reminder_not_four(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=11)
    assert process_due_reminders(db) == 1
    assert len(cards(db, debtor, NotificationType.REMINDER)) == 1
    assert sorted(r.reminder_day for r in db.scalars(select(Reminder))) == [3, 5, 7, 10]  # all four are recorded as handled


# --- who is never reminded --------------------------------------------------------------------------------------------


def test_a_paid_expense_gets_no_reminder(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=5, amount=100000)
    pay(db, space, debtor, payer, 50000)  # confirmed: the share is settled
    assert process_due_reminders(db) == 0 and total(db, Notification) == 0


def test_a_payment_nobody_confirmed_does_not_count_as_paid(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=5)
    pay(db, space, debtor, payer, 50000, status=SettlementStatus.PENDING)
    assert process_due_reminders(db) == 1  # still owed until the payer confirms


def test_a_part_payment_reminds_for_what_is_left(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=5, amount=100000)
    pay(db, space, debtor, payer, 20000)
    process_due_reminders(db)
    [reminder] = cards(db, debtor, NotificationType.REMINDER)
    assert "300" in reminder.message and "500" not in reminder.message


@pytest.mark.parametrize("status", [ShareStatus.PENDING, ShareStatus.REJECTED])
def test_a_share_that_was_not_accepted_gets_no_reminder(db, pair, status):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=9, status=status)
    assert process_due_reminders(db) == 0 and total(db, Notification) == 0


def test_the_person_who_paid_is_never_reminded_about_their_own_share(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=9)
    process_due_reminders(db)
    assert cards(db, payer, NotificationType.REMINDER) == []


def test_a_debt_settled_between_two_reminder_days_stops_the_reminders(db, pair):
    payer, debtor, space = pair
    make_debt(db, space, payer, debtor, accepted_days_ago=4)
    process_due_reminders(db)
    pay(db, space, debtor, payer, 50000)
    assert process_due_reminders(db, utcnow() + timedelta(days=2)) == 0
    assert len(cards(db, debtor, NotificationType.REMINDER)) == 1


# --- reminders are pushed too -----------------------------------------------------------------------------------------


def test_a_reminder_is_queued_for_every_device_of_both_people(db, pair, push_on):
    payer, debtor, space = pair
    register(db, debtor, android_payload("https://ntfy.example.org/upD1"))
    register(db, debtor, android_payload("https://ntfy.example.org/upD2"))
    register(db, payer, android_payload("https://ntfy.example.org/upP1"))
    make_debt(db, space, payer, debtor, accepted_days_ago=4)
    process_due_reminders(db)
    db.expire_all()
    by_owner = {}
    for delivery in db.scalars(select(PushDelivery)):
        owner = db.get(Notification, delivery.notification_id).user_id
        by_owner[owner] = by_owner.get(owner, 0) + 1
    assert by_owner == {debtor.id: 2, payer.id: 1}


# --- recorded payments nobody answered: days 1, 3 and 7 ---------------------------------------------------------------


def test_an_unanswered_payment_is_chased_on_days_one_three_and_seven(db, pair):
    payer, payee, space = pair
    payment = pay(db, space, payee, payer, 50000, status=SettlementStatus.PENDING, days_ago=2)  # payee paid, payer must answer
    now = utcnow()
    assert process_pending_payment_reminders(db, now) == 1  # day 1
    assert process_pending_payment_reminders(db, now) == 0  # the same moment again
    assert process_pending_payment_reminders(db, now + timedelta(days=2)) == 1  # day 3
    assert process_pending_payment_reminders(db, now + timedelta(days=6)) == 1  # day 7
    assert process_pending_payment_reminders(db, now + timedelta(days=60)) == 0
    assert sorted(r.reminder_day for r in db.scalars(select(SettlementReminder))) == [1, 3, 7]
    assert len(cards(db, payer, NotificationType.PAYMENT_REMINDER)) == 3 and len(cards(db, payee, NotificationType.PAYMENT_REMINDER)) == 3
    assert all(c.ref_id == payment.id for c in cards(db, payer, NotificationType.PAYMENT_REMINDER))


def test_a_settled_payment_and_a_brand_new_one_are_not_chased(db, pair):
    payer, payee, space = pair
    pay(db, space, payee, payer, 50000, status=SettlementStatus.CONFIRMED, days_ago=9)
    pay(db, space, payee, payer, 50000, status=SettlementStatus.REJECTED, days_ago=9)
    pay(db, space, payee, payer, 50000, status=SettlementStatus.CANCELLED, days_ago=9)
    pay(db, space, payee, payer, 50000, status=SettlementStatus.PENDING, days_ago=0)
    assert process_pending_payment_reminders(db) == 0 and total(db, Notification) == 0


def test_a_payment_missed_for_a_week_gets_one_pair_of_cards(db, pair):
    payer, payee, space = pair
    pay(db, space, payee, payer, 50000, status=SettlementStatus.PENDING, days_ago=8)
    assert process_pending_payment_reminders(db) == 1
    assert total(db, Notification) == 2 and total(db, SettlementReminder) == 3


# --- the scheduler ----------------------------------------------------------------------------------------------------


def test_on_sqlite_the_single_process_always_runs_the_job(db):
    assert _lead(db, "payment_reminders") is True
