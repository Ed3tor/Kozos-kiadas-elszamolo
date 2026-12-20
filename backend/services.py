"""Szolgáltatásréteg: az API és az adatbázis közötti feldolgozás vezérlése."""

from __future__ import annotations

import logging
from datetime import date

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from backend import repository as repo
from backend.models import Expense, ExpenseShare, Group, Member
from backend.schemas import (
    BalanceOut,
    CategoryStat,
    ExpenseCreate,
    ExpenseOut,
    ShareOut,
    StatsOut,
    TransferOut,
)
from core.rules import ExpenseRecord, SplitMode, compute_balances, compute_shares, settle

logger = logging.getLogger("backend.services")


class NotFoundError(LookupError):
    """A kért erőforrás nem létezik."""


class ConflictError(ValueError):
    """Az adat ütközik egy meglévővel (pl. ismétlődő név)."""


class ExpenseService:
    """A csoportok, tagok és kiadások kezelése, valamint az elszámolás.

    A Session-t kívülről kapja; minden író művelet egy tranzakció, amely
    hiba esetén visszagörgetésre kerül.
    """

    def __init__(self, session: Session) -> None:
        self.session = session

    # --- belső segédek -------------------------------------------------
    def _commit(self) -> None:
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            logger.warning("Integritási hiba: %s", exc.orig)
            raise ConflictError("Az adat ütközik egy meglévő rekorddal.") from exc
        except SQLAlchemyError:
            self.session.rollback()
            logger.exception("Adatbázis-hiba mentés közben")
            raise

    def _require_group(self, group_id: int) -> Group:
        group = repo.get_group(self.session, group_id)
        if group is None:
            raise NotFoundError(f"Nincs {group_id} azonosítójú csoport.")
        return group

    # --- csoportok és tagok -------------------------------------------
    def list_groups(self) -> list[Group]:
        return repo.list_groups(self.session)

    def get_group(self, group_id: int) -> Group:
        return self._require_group(group_id)

    def create_group(self, name: str, member_names: list[str]) -> Group:
        names = [n.strip() for n in member_names if n.strip()]
        if len(set(names)) != len(names):
            raise ConflictError("A tagnevek nem ismétlődhetnek.")
        group = Group(name=name.strip(), members=[Member(name=n) for n in names])
        self.session.add(group)
        self._commit()
        logger.info("Új csoport: id=%s, név=%s, tagok=%d", group.id, group.name, len(names))
        return self._require_group(group.id)

    def add_member(self, group_id: int, name: str) -> Member:
        self._require_group(group_id)
        member = Member(group_id=group_id, name=name)
        self.session.add(member)
        self._commit()
        logger.info("Új tag: csoport=%s, tag=%s", group_id, member.id)
        return member

    # --- kiadások ------------------------------------------------------
    def add_expense(self, group_id: int, data: ExpenseCreate) -> tuple[ExpenseOut, bool]:
        """Kiadás rögzítése a felosztási szabály alkalmazásával.

        :returns: (kiadás, új-e). Ismételt ``client_request_id`` esetén a
            korábban létrehozott kiadást adja vissza, új rekord nélkül.
        """
        self._require_group(group_id)
        if data.client_request_id:
            existing = repo.get_expense_by_request_id(self.session, data.client_request_id)
            if existing is not None:
                if existing.group_id != group_id:
                    raise ConflictError("A kérésazonosító már egy másik csoportban szerepel.")
                logger.info("Ismételt beküldés kiszűrve: kiadás=%s", existing.id)
                return self.get_expense_out(existing.id, group_id), False

        member_ids = {m.id for m in repo.get_members(self.session, group_id)}
        participant_ids = [p.member_id for p in data.participants]
        if len(set(participant_ids)) != len(participant_ids):
            raise ValueError("Egy tag csak egyszer szerepelhet a résztvevők között.")
        unknown = (set(participant_ids) | {data.payer_id}) - member_ids
        if unknown:
            raise ValueError(f"A csoportban nem szereplő tag(ok): {sorted(unknown)}")

        values = {p.member_id: p.value for p in data.participants}
        shares = compute_shares(data.amount_huf, data.split_mode, values)  # SplitError → 422

        expense = Expense(
            group_id=group_id,
            payer_id=data.payer_id,
            description=data.description.strip(),
            category=data.category,
            amount_huf=data.amount_huf,
            split_mode=data.split_mode.value,
            spent_on=data.spent_on or date.today(),
            client_request_id=data.client_request_id,
            shares=[
                ExpenseShare(
                    member_id=mid,
                    weight=values[mid] if data.split_mode is SplitMode.SHARES else None,
                    amount_huf=amount,
                )
                for mid, amount in shares.items()
            ],
        )
        self.session.add(expense)
        self._commit()
        logger.info(
            "Új kiadás: id=%s, csoport=%s, %d Ft, mód=%s",
            expense.id, group_id, expense.amount_huf, expense.split_mode,
        )
        return self.get_expense_out(expense.id, group_id), True

    def get_expense_out(self, expense_id: int, group_id: int) -> ExpenseOut:
        for exp in repo.list_expenses(self.session, group_id):
            if exp.id == expense_id:
                return self._to_out(exp)
        raise NotFoundError(f"Nincs {expense_id} azonosítójú kiadás.")

    def list_expenses(self, group_id: int, category: str | None = None) -> list[ExpenseOut]:
        self._require_group(group_id)
        return [self._to_out(e) for e in repo.list_expenses(self.session, group_id, category)]

    @staticmethod
    def _to_out(exp: Expense) -> ExpenseOut:
        return ExpenseOut(
            id=exp.id, group_id=exp.group_id, payer_id=exp.payer_id,
            payer_name=exp.payer.name, description=exp.description,
            category=exp.category, amount_huf=exp.amount_huf,
            split_mode=SplitMode(exp.split_mode), spent_on=exp.spent_on,
            created_at=exp.created_at,
            shares=[
                ShareOut(member_id=s.member_id, member_name=s.member.name,
                         weight=s.weight, amount_huf=s.amount_huf)
                for s in exp.shares
            ],
        )

    # --- elszámolás és statisztika ------------------------------------
    def _records(self, group_id: int) -> tuple[list[Member], list[ExpenseRecord]]:
        members = repo.get_members(self.session, group_id)
        records = [
            ExpenseRecord(e.payer_id, e.amount_huf, {s.member_id: s.amount_huf for s in e.shares})
            for e in repo.list_expenses(self.session, group_id)
        ]
        return members, records

    def balances(self, group_id: int) -> list[BalanceOut]:
        self._require_group(group_id)
        members, records = self._records(group_id)
        balances = compute_balances([m.id for m in members], records)
        paid = {m.id: 0 for m in members}
        for rec in records:
            paid[rec.payer_id] += rec.amount
        return [
            BalanceOut(member_id=m.id, name=m.name, paid_huf=paid[m.id],
                       owed_huf=paid[m.id] - balances[m.id], balance_huf=balances[m.id])
            for m in members
        ]

    def settlement(self, group_id: int) -> list[TransferOut]:
        self._require_group(group_id)
        members, records = self._records(group_id)
        names = {m.id: m.name for m in members}
        transfers = settle(compute_balances(names, records))
        return [
            TransferOut(from_member_id=t.from_member, from_name=names[t.from_member],
                        to_member_id=t.to_member, to_name=names[t.to_member],
                        amount_huf=t.amount)
            for t in transfers
        ]

    def stats(self, group_id: int) -> StatsOut:
        self._require_group(group_id)
        rows = repo.category_totals(self.session, group_id)
        return StatsOut(
            total_huf=sum(r[1] for r in rows),
            expense_count=sum(r[2] for r in rows),
            by_category=[CategoryStat(category=c, total_huf=t, count=n) for c, t, n in rows],
        )
