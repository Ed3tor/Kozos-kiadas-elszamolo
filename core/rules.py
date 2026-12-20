"""Témaspecifikus feldolgozási szabály: kiadások felosztása és elszámolás.

Minden függvény tiszta (mellékhatásmentes): azonos bemenetre azonos
eredményt ad, nem módosítja a bemenetét, és nem végez fájl-, adatbázis-
vagy hálózati műveletet. Az összegek egész forintban (int) szerepelnek,
így nincs lebegőpontos kerekítési hiba.

A szabály két lépése:

1. ``compute_shares`` – egy kiadás felosztása a résztvevők között
   (egyenlő, arányos vagy pontos összegű felosztás). A nem osztható
   maradék forintokat a legnagyobb maradék módszerével, determinisztikus
   sorrendben osztja ki.
2. ``compute_balances`` + ``settle`` – a tagok egyenlegéből
   (fizetett − ráeső rész) mohó módszerrel utalási javaslatot készít,
   amely legfeljebb ``n − 1`` utalással kiegyenlít mindenkit.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Mapping


class SplitMode(str, Enum):
    """A kiadás felosztásának módja."""

    EQUAL = "equal"  # egyenlő részek
    SHARES = "shares"  # arányos (súlyok, pl. pizzaszeletek)
    EXACT = "exact"  # pontosan megadott összegek


class SplitError(ValueError):
    """Érvénytelen felosztási vagy elszámolási bemenet."""


@dataclass(frozen=True)
class ExpenseRecord:
    """Egy kiadás a szabály szempontjából: ki fizette, és kire mennyi esik."""

    payer_id: int
    amount: int
    shares: Mapping[int, int]


@dataclass(frozen=True)
class Transfer:
    """Utalási javaslat: ``from_member`` fizessen ``amount`` Ft-ot ``to_member``-nek."""

    from_member: int
    to_member: int
    amount: int


def _largest_remainder(amount: int, weights: Mapping[int, int]) -> dict[int, int]:
    """Arányos felosztás egész forintra, a legnagyobb maradék módszerével.

    A maradék forintokat a legnagyobb törtrészű tagok kapják; egyenlő
    törtrésznél a kisebb tagazonosító élvez elsőbbséget.
    """
    total_weight = sum(weights.values())
    base = {mid: amount * w // total_weight for mid, w in weights.items()}
    remainder = amount - sum(base.values())
    order = sorted(
        weights,
        key=lambda mid: (-(amount * weights[mid] % total_weight), mid),
    )
    bonus = set(order[:remainder])
    return {mid: base[mid] + (1 if mid in bonus else 0) for mid in sorted(weights)}


def compute_shares(
    amount: int, mode: SplitMode | str, participants: Mapping[int, int | None]
) -> dict[int, int]:
    """Kiszámolja, hogy egy kiadásból kire mennyi esik.

    :param amount: a kiadás teljes összege forintban (pozitív egész).
    :param mode: a felosztás módja.
    :param participants: tagazonosító → érték. ``EQUAL`` módban az érték
        figyelmen kívül marad, ``SHARES`` módban pozitív súly,
        ``EXACT`` módban nemnegatív forintösszeg.
    :returns: tagazonosító → ráeső összeg; az összegek összege mindig
        pontosan ``amount``.
    :raises SplitError: hibás bemenet esetén.
    """
    try:
        mode = SplitMode(mode)
    except ValueError as exc:
        raise SplitError(f"Ismeretlen felosztási mód: {mode!r}") from exc
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise SplitError("A kiadás összegének pozitív egész forintnak kell lennie.")
    if not participants:
        raise SplitError("Legalább egy résztvevő szükséges.")

    if mode is SplitMode.EQUAL:
        return _largest_remainder(amount, {mid: 1 for mid in participants})

    values = dict(participants)
    if any(v is None or not isinstance(v, int) or isinstance(v, bool) for v in values.values()):
        raise SplitError("Minden résztvevőhöz egész értéket kell megadni.")

    if mode is SplitMode.SHARES:
        if any(v <= 0 for v in values.values()):
            raise SplitError("Az arányos felosztás súlyainak pozitívnak kell lenniük.")
        return _largest_remainder(amount, values)

    # SplitMode.EXACT
    if any(v < 0 for v in values.values()):
        raise SplitError("A pontos összegek nem lehetnek negatívak.")
    if sum(values.values()) != amount:
        raise SplitError(
            f"A megadott részösszegek ({sum(values.values())} Ft) nem egyeznek "
            f"a kiadás összegével ({amount} Ft)."
        )
    return {mid: values[mid] for mid in sorted(values)}


def compute_balances(
    member_ids: Iterable[int], expenses: Iterable[ExpenseRecord]
) -> dict[int, int]:
    """Tagonkénti egyenleg: amit fizetett, mínusz ami rá esik.

    Pozitív egyenleg: a tagnak jár pénz; negatív: tartozik.
    """
    balances = {mid: 0 for mid in member_ids}
    for expense in expenses:
        if sum(expense.shares.values()) != expense.amount:
            raise SplitError("A kiadás részeinek összege nem egyezik az összeggel.")
        unknown = ({expense.payer_id} | set(expense.shares)) - set(balances)
        if unknown:
            raise SplitError(f"Ismeretlen tag(ok) a kiadásban: {sorted(unknown)}")
        balances[expense.payer_id] += expense.amount
        for mid, share in expense.shares.items():
            balances[mid] -= share
    return balances


def settle(balances: Mapping[int, int]) -> list[Transfer]:
    """Utalási javaslat az egyenlegek kiegyenlítésére (mohó módszer).

    Mindig a legnagyobb tartozó fizet a legnagyobb hitelezőnek, amíg
    mindenki nullára nem kerül; egyenlőségnél a kisebb azonosító az első.
    Legfeljebb ``n − 1`` utalást ad; ez nem mindig a matematikai minimum
    (az NP-nehéz), de egyszerű, determinisztikus és ellenőrizhető.

    :raises SplitError: ha az egyenlegek összege nem nulla.
    """
    if sum(balances.values()) != 0:
        raise SplitError("Az egyenlegek összegének nullának kell lennie.")
    remaining = {mid: bal for mid, bal in balances.items() if bal != 0}
    transfers: list[Transfer] = []
    while remaining:
        debtor = min(remaining, key=lambda mid: (remaining[mid], mid))
        creditor = min(remaining, key=lambda mid: (-remaining[mid], mid))
        amount = min(-remaining[debtor], remaining[creditor])
        transfers.append(Transfer(debtor, creditor, amount))
        remaining = {
            mid: bal + (amount if mid == debtor else 0) - (amount if mid == creditor else 0)
            for mid, bal in remaining.items()
        }
        remaining = {mid: bal for mid, bal in remaining.items() if bal != 0}
    return transfers
