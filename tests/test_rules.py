"""Egységtesztek a témaspecifikus szabályhoz (felosztás és elszámolás).

Az elvárt eredmények kézzel, a szabályból levezetve szerepelnek.
"""

from __future__ import annotations

import pytest

from core.rules import (
    ExpenseRecord,
    SplitError,
    Transfer,
    compute_balances,
    compute_shares,
    settle,
)


@pytest.mark.parametrize(
    ("amount", "mode", "participants", "expected"),
    [
        # normál eset: 6000 Ft három főre egyenlően → 2000-2000-2000
        (6000, "equal", {1: None, 2: None, 3: None}, {1: 2000, 2: 2000, 3: 2000}),
        # határeset: 1000 / 3 = 333 maradék 1 → a maradék a legkisebb azonosítóé
        (1000, "equal", {1: None, 2: None, 3: None}, {1: 334, 2: 333, 3: 333}),
        # pizza szeletek szerint: 2:4 arány, 6000 Ft → 2000 és 4000
        (6000, "shares", {1: 2, 2: 4}, {1: 2000, 2: 4000}),
        # arányos, kerekítéssel: 1000 * 2/3 = 666,67; 1000 * 1/3 = 333,33
        # → alap 666 + 333 = 999, a maradék 1 Ft a nagyobb törtrészűé (1-es tag)
        (1000, "shares", {1: 2, 2: 1}, {1: 667, 2: 333}),
        # pontos összegek: összegük egyezik a kiadással
        (5000, "exact", {1: 1500, 2: 3500}, {1: 1500, 2: 3500}),
        # határeset: egyetlen résztvevő viseli a teljes összeget
        (1, "equal", {7: None}, {7: 1}),
        # határeset: 0 Ft-os rész pontos módban megengedett
        (300, "exact", {1: 300, 2: 0}, {1: 300, 2: 0}),
    ],
)
def test_compute_shares_valid(amount, mode, participants, expected):
    result = compute_shares(amount, mode, participants)
    assert result == expected
    assert sum(result.values()) == amount


@pytest.mark.parametrize(
    ("amount", "mode", "participants", "message"),
    [
        (0, "equal", {1: None}, "pozitív"),
        (-500, "equal", {1: None}, "pozitív"),
        (1000, "equal", {}, "Legalább egy"),
        (1000, "shares", {1: 0, 2: 1}, "pozitív"),
        (1000, "shares", {1: None, 2: 1}, "egész"),
        (1000, "exact", {1: 400, 2: 500}, "nem egyeznek"),
        (1000, "exact", {1: 1200, 2: -200}, "negatív"),
        (1000, "fele-fele", {1: None}, "Ismeretlen"),
    ],
)
def test_compute_shares_invalid(amount, mode, participants, message):
    with pytest.raises(SplitError, match=message):
        compute_shares(amount, mode, participants)


def test_compute_shares_does_not_modify_input():
    participants = {2: 1, 1: 3}
    compute_shares(400, "shares", participants)
    assert participants == {2: 1, 1: 3}


def test_balances_and_settlement():
    # Anna(1) fizet 9000-et hármunkra egyenlően (3000/fő),
    # Bence(2) fizet 3000-et Bence:Csilla = 1:2 arányban (1000 / 2000).
    expenses = [
        ExpenseRecord(payer_id=1, amount=9000, shares={1: 3000, 2: 3000, 3: 3000}),
        ExpenseRecord(payer_id=2, amount=3000, shares={2: 1000, 3: 2000}),
    ]
    balances = compute_balances([1, 2, 3], expenses)
    # Anna: +9000 − 3000 = 6000; Bence: +3000 − 3000 − 1000 = −1000; Csilla: −5000
    assert balances == {1: 6000, 2: -1000, 3: -5000}
    # A legnagyobb tartozó (Csilla) fizet a legnagyobb hitelezőnek (Anna), aztán Bence.
    assert settle(balances) == [Transfer(3, 1, 5000), Transfer(2, 1, 1000)]


@pytest.mark.parametrize(
    ("balances", "expected"),
    [
        ({1: 0, 2: 0}, []),  # határeset: mindenki kvitt
        ({1: 500, 2: -500}, [Transfer(2, 1, 500)]),
        # két egyforma hitelező: a kisebb azonosító az első
        ({1: 100, 2: 100, 3: -200}, [Transfer(3, 1, 100), Transfer(3, 2, 100)]),
    ],
)
def test_settle_edge_cases(balances, expected):
    assert settle(balances) == expected


def test_settle_rejects_unbalanced_input():
    with pytest.raises(SplitError, match="nullának"):
        settle({1: 100, 2: -50})
