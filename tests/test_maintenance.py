"""Egységtesztek a karbantartási döntésekhez, helyettesített szolgáltatói válaszokkal.

Valódi Render API-t vagy felhős erőforrást a tesztek nem érnek el:
minden szolgáltatói hívás ``httpx.MockTransport``-on megy.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import Session

from maintenance.backup import BackupError, create_backup, load_backup, restore_backup, verify_restore
from maintenance.config import MaintenanceSettings
from maintenance.controller import SwapAborted, SwapController
from maintenance.decisions import decide_maintenance
from maintenance.render_client import RenderApiError, RenderClient
from maintenance.state import StateStore, SwapRun

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


async def _no_sleep(_seconds: float) -> None:
    return None


def _client(handler) -> RenderClient:
    return RenderClient("teszt-kulcs", base_url="https://render.test/v1",
                        transport=httpx.MockTransport(handler), sleep=_no_sleep, max_attempts=3)


# --- 1. időzített ellenőrzés döntése --------------------------------------------
@pytest.mark.parametrize(
    ("postgres", "error", "maintenance_at", "completed", "expected_action"),
    [
        # lejárat messze → nincs teendő
        ({"id": "dpg-a", "status": "available", "expiresAt": "2027-01-15T00:00:00Z"},
         None, None, [], "none"),
        # lejárat 3 napon belül (küszöb 5 nap) → csere
        ({"id": "dpg-a", "status": "available", "expiresAt": "2026-12-23T00:00:00Z"},
         None, None, [], "swap"),
        # határeset: pontosan a küszöbön (5 nap) → csere
        ({"id": "dpg-a", "status": "available", "expiresAt": "2026-12-25T12:00:00Z"},
         None, None, [], "swap"),
        # kapcsolódási hiba → NEM indokol cserét
        (None, "ConnectTimeout", None, [], "none"),
        # tervezett karbantartás ideje elérkezett (más időzónában megadva is)
        ({"id": "dpg-a", "status": "available", "expiresAt": None}, None,
         datetime(2026, 12, 20, 13, 0, tzinfo=timezone(timedelta(hours=2))), [], "swap"),
        # ugyanez a karbantartás már teljesült → nem indul újra
        ({"id": "dpg-a", "status": "available", "expiresAt": None}, None,
         datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc),
         ["planned:2026-12-20T11:00:00+00:00"], "none"),
        # csere után az ÚJ példányon sem indítja újra ugyanazt a teljesített kérést
        ({"id": "dpg-uj", "status": "available", "expiresAt": "2027-01-19T00:00:00Z"}, None,
         datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc),
         ["planned:2026-12-20T11:00:00+00:00"], "none"),
        # a példány nem 'available' → automatikusan nem cserél
        ({"id": "dpg-a", "status": "creating", "expiresAt": "2026-12-21T00:00:00Z"},
         None, None, [], "none"),
    ],
)
def test_decide_maintenance(postgres, error, maintenance_at, completed, expected_action):
    if maintenance_at is not None:
        maintenance_at = maintenance_at.astimezone(timezone.utc)
    result = decide_maintenance(postgres, NOW, expiry_threshold=timedelta(days=5),
                                maintenance_at=maintenance_at, completed_keys=completed,
                                error=error)
    assert result.action == expected_action


# --- 2. átmeneti szolgáltatói hiba ------------------------------------------------
@pytest.mark.parametrize(
    ("responses", "expect_ok", "expected_calls"),
    [
        # 503, majd 429 Retry-After-rel, majd siker → 3 hívás, siker
        ([503, 429, 200], True, 3),
        # végig 503 → a próbálkozások elfogynak (max 3), hiba
        ([503, 503, 503, 503], False, 3),
        # jogosultsági hiba → nincs újrapróbálkozás
        ([403, 200], False, 1),
    ],
)
def test_render_client_retries_transient_errors(responses, expect_ok, expected_calls):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        status = responses[len(calls)]
        calls.append(request)
        headers = {"Retry-After": "1"} if status == 429 else {}
        body = {"id": "dpg-a", "status": "available"} if status == 200 else {"message": "x"}
        return httpx.Response(status, json=body, headers=headers)

    async def scenario():
        async with _client(handler) as client:
            return await client.get_postgres("dpg-a")

    if expect_ok:
        assert asyncio.run(scenario())["status"] == "available"
    else:
        with pytest.raises(RenderApiError):
            asyncio.run(scenario())
    assert len(calls) == expected_calls


# --- 3. hiányzó vagy hibás mentés ------------------------------------------------
def test_backup_roundtrip_and_corruption(engine, tmp_path):
    from scripts.init_db import SEED_FILE, load_seed

    with Session(engine) as session:
        load_seed(session, json.loads(SEED_FILE.read_text(encoding="utf-8")))
    path = create_backup(engine, "dpg-forras", tmp_path)
    backup = load_backup(path)
    assert backup["row_counts"]["expenses"] == 8

    # Helyes visszaállítás: tartalom, kapcsolatok, szabály és azonosítóképzés egyezik
    restore_backup(engine, backup, allow_clean=True)
    assert verify_restore(engine, backup) == []
    # Nem üres célba tisztítási engedély nélkül nem állít vissza
    with pytest.raises(BackupError, match="nem üres"):
        restore_backup(engine, backup, allow_clean=False)

    # Hiányzó mentés
    with pytest.raises(BackupError, match="nem található"):
        load_backup(tmp_path / "nincs.json")
    # Sérült JSON
    broken = tmp_path / "broken.json"
    broken.write_text(path.read_text(encoding="utf-8")[:200], encoding="utf-8")
    with pytest.raises(BackupError, match="sérült"):
        load_backup(broken)
    # Utólag módosított tartalom → ellenőrzőösszeg-hiba
    tampered = json.loads(path.read_text(encoding="utf-8"))
    tampered["tables"]["expenses"][0]["amount_huf"] += 1
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(BackupError, match="ellenőrzőösszeg"):
        load_backup(tampered_path)


# --- 4. félbeszakadt létrehozás utáni újrafuttatás ----------------------------------
def _settings(tmp_path: Path) -> MaintenanceSettings:
    base = MaintenanceSettings.from_env()
    return replace(base, render_api_key="k", owner_id="tea-1", service_id="srv-1",
                   initial_postgres_id="dpg-old", backend_public_url="https://b.test",
                   state_dir=tmp_path, backup_dir=tmp_path, new_db_plan="free")


@pytest.mark.parametrize(
    ("found", "expected_id", "expect_post"),
    [
        # a korábbi futás kérése mégis létrehozta → átvesszük, NEM hozunk létre újat
        ([{"id": "dpg-new", "name": "kk-run1"}], "dpg-new", False),
        # nem jött létre → biztonságosan létrehozható
        ([], "dpg-created", True),
    ],
)
def test_resume_after_interrupted_create(tmp_path, found, expected_id, expect_post):
    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/postgres"):
            assert request.url.params.get("name") == "kk-run1"
            return httpx.Response(200, json=[{"postgres": p, "cursor": "c"} for p in found])
        if request.method == "POST" and request.url.path.endswith("/postgres"):
            posts.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "dpg-created", "status": "creating"})
        return httpx.Response(404, json={"message": "nem várt hívás"})

    store = StateStore(tmp_path / "state.json")
    controller = SwapController(_settings(tmp_path), _client(handler), store)
    run = SwapRun(run_id="run1", reason="teszt", key="k1", source_id="dpg-old",
                  new_postgres_name="kk-run1", create_requested=True)
    controller.state.current_run = run

    asyncio.run(controller.step_create_new_instance(run))

    assert run.new_postgres_id == expected_id
    assert bool(posts) is expect_post
    if expect_post:
        assert posts[0]["plan"] == "free" and posts[0]["name"] == "kk-run1"


def test_uncertain_create_with_duplicates_aborts(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("időtúllépés", request=request)
        return httpx.Response(200, json=[{"postgres": {"id": "dpg-1"}, "cursor": "a"},
                                         {"postgres": {"id": "dpg-2"}, "cursor": "b"}])

    controller = SwapController(_settings(tmp_path), _client(handler),
                                StateStore(tmp_path / "state.json"))
    run = SwapRun(run_id="run2", reason="teszt", key="k2", source_id="dpg-old",
                  new_postgres_name="kk-run2")
    controller.state.current_run = run
    with pytest.raises(SwapAborted, match="Nem állapítható meg"):
        asyncio.run(controller.step_create_new_instance(run))
    assert run.new_postgres_id is None
    # a kérés ténye rögzítve maradt, így a 'resume' újra egyeztet
    assert StateStore(tmp_path / "state.json").load().current_run.create_requested
