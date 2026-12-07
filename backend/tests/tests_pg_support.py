"""A due debt for the PostgreSQL tests (the same data the SQLite reminder tests build in test_reminders.py)."""

from datetime import date, timedelta

from app.database import utcnow
from app.models.expense import Expense, SplitType
from app.models.expense_split import ExpenseShare, ShareStatus
from app.models.group import Space
from app.models.group_member import SpaceMember


def make_due_debt(db, payer, debtor, accepted_days_ago: int = 4, amount: int = 100000):
    """`payer` paid `amount`, split equally with `debtor`, who accepted `accepted_days_ago` days ago: a day-3 reminder is due."""
    space = Space(name="Weekend Trip", icon="trip", currency="INR", created_by=payer.id)
    db.add(space)
    db.flush()
    db.add_all(
        [SpaceMember(space_id=space.id, user_id=payer.id, position=1), SpaceMember(space_id=space.id, user_id=debtor.id, position=2)]
    )
    expense = Expense(
        space_id=space.id, paid_by=payer.id, created_by=payer.id, description="Dinner", amount_minor=amount,
        split_type=SplitType.EQUAL, date=date.today(),
    )
    db.add(expense)
    db.flush()
    now = utcnow()
    db.add(ExpenseShare(expense_id=expense.id, user_id=payer.id, amount_minor=amount // 2, status=ShareStatus.ACCEPTED, responded_at=now))
    db.add(
        ExpenseShare(
            expense_id=expense.id, user_id=debtor.id, amount_minor=amount // 2, status=ShareStatus.ACCEPTED,
            responded_at=now - timedelta(days=accepted_days_ago),
        )
    )
    db.commit()
    return space, expense
