"""Adatelérési réteg: csak lekérdezések és mentések, üzleti logika nélkül."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from backend.models import Expense, ExpenseShare, Group, Member


def list_groups(session: Session) -> list[Group]:
    stmt = select(Group).options(selectinload(Group.members)).order_by(Group.id)
    return list(session.scalars(stmt))


def get_group(session: Session, group_id: int) -> Group | None:
    stmt = select(Group).options(selectinload(Group.members)).where(Group.id == group_id)
    return session.scalars(stmt).first()


def get_members(session: Session, group_id: int) -> list[Member]:
    stmt = select(Member).where(Member.group_id == group_id).order_by(Member.id)
    return list(session.scalars(stmt))


def list_expenses(
    session: Session, group_id: int, category: str | None = None
) -> list[Expense]:
    stmt = (
        select(Expense)
        .options(
            selectinload(Expense.shares).selectinload(ExpenseShare.member),
            selectinload(Expense.payer),
        )
        .where(Expense.group_id == group_id)
        .order_by(Expense.spent_on.desc(), Expense.id.desc())
    )
    if category:
        stmt = stmt.where(Expense.category == category)
    return list(session.scalars(stmt))


def get_expense_by_request_id(session: Session, request_id: str) -> Expense | None:
    stmt = select(Expense).where(Expense.client_request_id == request_id)
    return session.scalars(stmt).first()


def category_totals(session: Session, group_id: int) -> list[tuple[str, int, int]]:
    stmt = (
        select(Expense.category, func.sum(Expense.amount_huf), func.count(Expense.id))
        .where(Expense.group_id == group_id)
        .group_by(Expense.category)
        .order_by(func.sum(Expense.amount_huf).desc())
    )
    return [(cat, int(total), int(cnt)) for cat, total, cnt in session.execute(stmt)]
