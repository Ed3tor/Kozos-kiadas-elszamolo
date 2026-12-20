"""API-integrációs teszt: API-kérés → feldolgozás → tesztadatbázis → API-válasz."""

from __future__ import annotations

from sqlalchemy import func, select

from backend.models import Expense, ExpenseShare


def test_expense_flow_through_api_and_database(client, db_session_factory):
    # Csoport létrehozása tagokkal
    resp = client.post("/groups", json={"name": "Teszt albérlet",
                                        "members": ["Anna", "Bence", "Csilla"]})
    assert resp.status_code == 201
    group = resp.json()
    ids = {m["name"]: m["id"] for m in group["members"]}

    # Pizza szeletek szerint: Anna fizet 12 000 Ft-ot, arány 2:4:6
    payload = {
        "payer_id": ids["Anna"], "description": "Pizza", "category": "étel",
        "amount_huf": 12000, "split_mode": "shares",
        "participants": [{"member_id": ids["Anna"], "value": 2},
                         {"member_id": ids["Bence"], "value": 4},
                         {"member_id": ids["Csilla"], "value": 6}],
        "spent_on": "2026-12-08", "client_request_id": "req-1",
    }
    resp = client.post(f"/groups/{group['id']}/expenses", json=payload)
    assert resp.status_code == 201
    shares = {s["member_name"]: s["amount_huf"] for s in resp.json()["shares"]}
    assert shares == {"Anna": 2000, "Bence": 4000, "Csilla": 6000}

    # Ismételt beküldés ugyanazzal a kérésazonosítóval: nincs új rekord
    again = client.post(f"/groups/{group['id']}/expenses", json=payload)
    assert again.status_code == 200
    assert again.json()["id"] == resp.json()["id"]

    # Az adatbázis állapota: 1 kiadás, 3 rész
    with db_session_factory() as session:
        assert session.scalar(select(func.count(Expense.id))) == 1
        assert session.scalar(select(func.sum(ExpenseShare.amount_huf))) == 12000

    # Visszaolvasás és elszámolás az API-n keresztül
    expenses = client.get(f"/groups/{group['id']}/expenses").json()
    assert [e["description"] for e in expenses] == ["Pizza"]
    settlement = client.get(f"/groups/{group['id']}/settlement").json()
    assert [(t["from_name"], t["to_name"], t["amount_huf"]) for t in settlement] == [
        ("Csilla", "Anna", 6000), ("Bence", "Anna", 4000)]

    # Hibás bemenet és nem létező adat
    bad = dict(payload, split_mode="exact", client_request_id="req-2",
               participants=[{"member_id": ids["Anna"], "value": 100}])
    assert client.post(f"/groups/{group['id']}/expenses", json=bad).status_code == 422
    assert client.get("/groups/9999/balances").status_code == 404
    assert client.post("/groups", json={"name": ""}).status_code == 422


def test_read_only_mode_blocks_writes(client, monkeypatch):
    from dataclasses import replace

    from backend import main

    monkeypatch.setattr(main, "settings", replace(main.settings, read_only=True))
    assert client.post("/groups", json={"name": "X"}).status_code == 503
    assert client.get("/groups").status_code == 200
