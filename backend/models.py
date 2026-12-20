"""SQLAlchemy ORM adatbázismodellek."""

from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """Aktuális időpont UTC-ben."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Közös ORM-alaposztály."""


class Group(Base):
    """Elszámolási csoport (pl. lakótársak, kirándulás)."""

    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    members: Mapped[list[Member]] = relationship(
        back_populates="group", order_by="Member.id", cascade="all, delete-orphan"
    )


class Member(Base):
    """A csoport egy tagja."""

    __tablename__ = "members"
    __table_args__ = (UniqueConstraint("group_id", "name", name="uq_member_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))

    group: Mapped[Group] = relationship(back_populates="members")


class Expense(Base):
    """Egy kiadás: ki fizette, mennyit, hogyan kell felosztani."""

    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"))
    payer_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    description: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(40))
    amount_huf: Mapped[int] = mapped_column(Integer)
    split_mode: Mapped[str] = mapped_column(String(10))
    spent_on: Mapped[date] = mapped_column(Date)
    client_request_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    payer: Mapped[Member] = relationship()
    shares: Mapped[list[ExpenseShare]] = relationship(
        back_populates="expense", order_by="ExpenseShare.member_id",
        cascade="all, delete-orphan",
    )


class ExpenseShare(Base):
    """Egy kiadás egy tagra eső része (a szabály tárolt eredménye)."""

    __tablename__ = "expense_shares"
    __table_args__ = (UniqueConstraint("expense_id", "member_id", name="uq_share"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expense_id: Mapped[int] = mapped_column(ForeignKey("expenses.id", ondelete="CASCADE"))
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id"))
    weight: Mapped[int | None] = mapped_column(Integer, nullable=True)
    amount_huf: Mapped[int] = mapped_column(Integer)

    expense: Mapped[Expense] = relationship(back_populates="shares")
    member: Mapped[Member] = relationship()


class MaintenanceProbe(Base):
    """A karbantartó program próbaírásainak táblája (írhatóság igazolása)."""

    __tablename__ = "maintenance_probes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
