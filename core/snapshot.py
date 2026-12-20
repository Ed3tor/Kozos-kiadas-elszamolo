"""Tiszta függvények táblaszintű adatpillanatképekhez.

A karbantartó program a mentés és a visszaállított adatbázis tartalmát
ilyen ``{tábla: [sor, ...]}`` szerkezetben hasonlítja össze, és ugyanígy
számolja újra a témaspecifikus szabály eredményét (elszámolás csoportonként).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Sequence

from core.rules import ExpenseRecord, compute_balances, settle

Tables = Mapping[str, Sequence[Mapping[str, Any]]]


def settlements_from_tables(tables: Tables) -> dict[int, list[tuple[int, int, int]]]:
    """Csoportonkénti utalási javaslat a nyers táblasorokból.

    :returns: csoportazonosító → [(tartozó, hitelező, összeg), ...]
    """
    members_by_group: dict[int, list[int]] = defaultdict(list)
    for member in tables.get("members", []):
        members_by_group[member["group_id"]].append(member["id"])

    shares_by_expense: dict[int, dict[int, int]] = defaultdict(dict)
    for share in tables.get("expense_shares", []):
        shares_by_expense[share["expense_id"]][share["member_id"]] = share["amount_huf"]

    expenses_by_group: dict[int, list[ExpenseRecord]] = defaultdict(list)
    for exp in tables.get("expenses", []):
        expenses_by_group[exp["group_id"]].append(
            ExpenseRecord(exp["payer_id"], exp["amount_huf"], shares_by_expense[exp["id"]])
        )

    result: dict[int, list[tuple[int, int, int]]] = {}
    for group in tables.get("groups", []):
        gid = group["id"]
        balances = compute_balances(members_by_group[gid], expenses_by_group[gid])
        result[gid] = [(t.from_member, t.to_member, t.amount) for t in settle(balances)]
    return result


def find_orphans(tables: Tables) -> list[str]:
    """Hivatkozási hibák keresése (idegen kulcs, ami nem létező sorra mutat)."""
    ids = {name: {row["id"] for row in rows} for name, rows in tables.items()}
    checks = [
        ("members", "group_id", "groups"),
        ("expenses", "group_id", "groups"),
        ("expenses", "payer_id", "members"),
        ("expense_shares", "expense_id", "expenses"),
        ("expense_shares", "member_id", "members"),
    ]
    problems = []
    for table, column, target in checks:
        for row in tables.get(table, []):
            if row[column] not in ids.get(target, set()):
                problems.append(f"{table}#{row['id']}.{column}={row[column]} -> {target}")
    return problems
