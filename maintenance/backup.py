"""Mentés (JSON export) és visszaállítás (import) ellenőrzéssel.

A mentés formátuma egyetlen JSON fájl::

    {"format": "kozos-kassza-backup", "version": 1,
     "created_at": "...Z", "source_id": "dpg-...",
     "tables": {"groups": [...], ...}, "max_ids": {...},
     "row_counts": {...}, "checksum": "sha256..."}

A visszaállítás a séma létrehozása után táblánként, a kapcsolatok
sorrendjében tölt vissza, majd beállítja az azonosító-szekvenciákat, hogy
az új rekordok ne ütközzenek. Az ellenőrzés a sorok tartalmát, a
kapcsolatokat, az azonosítóképzést és a feldolgozási szabály eredményét
(csoportonkénti elszámolás) is összeveti.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Date, DateTime, Engine, func, insert, select, text
from sqlalchemy.orm import Session

from backend.models import Base, MaintenanceProbe
from core.snapshot import find_orphans, settlements_from_tables

logger = logging.getLogger("maintenance.backup")

FORMAT = "kozos-kassza-backup"
VERSION = 1


class BackupError(Exception):
    """Hiányzó, sérült vagy nem visszaállítható mentés."""


def _encode(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is None:  # SQLite időzóna nélkül tárol: UTC-nek tekintjük
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _decode(column_type: Any, value: Any) -> Any:
    if value is None:
        return None
    if isinstance(column_type, DateTime):
        return datetime.fromisoformat(value)
    if isinstance(column_type, Date):
        return date.fromisoformat(value)
    return value


def export_tables(engine: Engine) -> dict[str, list[dict[str, Any]]]:
    """Az összes alkalmazási tábla sorai azonosító szerint rendezve."""
    tables: dict[str, list[dict[str, Any]]] = {}
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            rows = conn.execute(select(table).order_by(table.c.id)).mappings()
            tables[table.name] = [{k: _encode(v) for k, v in row.items()} for row in rows]
    return tables


def checksum(tables: dict) -> str:
    """A táblatartalom ellenőrzőösszege (kanonikus JSON SHA-256)."""
    canonical = json.dumps(tables, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_backup(engine: Engine, source_id: str, backup_dir: Path) -> Path:
    """Aktuális állapot mentése tartós helyi fájlba (atomikus írással)."""
    tables = export_tables(engine)
    created = datetime.now(timezone.utc)
    payload = {
        "format": FORMAT,
        "version": VERSION,
        "created_at": created.isoformat(),
        "source_id": source_id,
        "tables": tables,
        "max_ids": {name: max((r["id"] for r in rows), default=0)
                    for name, rows in tables.items()},
        "row_counts": {name: len(rows) for name, rows in tables.items()},
        "checksum": checksum(tables),
    }
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / f"backup_{source_id}_{created:%Y%m%dT%H%M%SZ}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    logger.info("Mentés kész: %s (%s sor)", path.name, sum(payload["row_counts"].values()))
    return path


def load_backup(path: Path | str) -> dict:
    """Mentés beolvasása és épségének ellenőrzése.

    :raises BackupError: ha a fájl hiányzik, sérült vagy nem ilyen formátumú.
    """
    path = Path(path)
    if not path.is_file():
        raise BackupError(f"A mentés nem található: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BackupError(f"A mentés sérült (nem érvényes JSON): {path.name}") from exc
    if not isinstance(payload, dict) or payload.get("format") != FORMAT:
        raise BackupError("Ismeretlen mentésformátum.")
    if payload.get("version") != VERSION:
        raise BackupError(f"Nem támogatott mentésverzió: {payload.get('version')}")
    for key in ("created_at", "source_id", "tables", "checksum"):
        if key not in payload:
            raise BackupError(f"Hiányzó mező a mentésben: {key}")
    expected = {t.name for t in Base.metadata.sorted_tables}
    if set(payload["tables"]) != expected:
        raise BackupError("A mentés táblái nem egyeznek az alkalmazás sémájával.")
    if checksum(payload["tables"]) != payload["checksum"]:
        raise BackupError("A mentés ellenőrzőösszege nem egyezik (sérült vagy módosított).")
    return payload


def _app_row_count(engine: Engine) -> int:
    Base.metadata.create_all(engine)
    with engine.connect() as conn:
        return sum(conn.scalar(select(func.count()).select_from(t)) or 0
                   for t in Base.metadata.sorted_tables)


def restore_backup(engine: Engine, backup: dict, *, allow_clean: bool = False) -> None:
    """Mentés visszaállítása a céladatbázisba egyetlen tranzakcióban.

    :param allow_clean: ha a cél nem üres, kiürítheti-e az alkalmazás
        tábláit. Csak a futás saját, nyilvántartott céljánál engedélyezett.
    :raises BackupError: ha a cél nem üres és nincs engedély a tisztításra.
    """
    if _app_row_count(engine) and not allow_clean:
        raise BackupError("A céladatbázis nem üres; tisztítás nem engedélyezett.")
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
        for table in Base.metadata.sorted_tables:
            rows = backup["tables"][table.name]
            if rows:
                decoded = [{k: _decode(table.c[k].type, v) for k, v in row.items()}
                           for row in rows]
                conn.execute(insert(table), decoded)
        if engine.dialect.name == "postgresql":
            for table in Base.metadata.sorted_tables:
                conn.execute(text(
                    f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table.name}), 1), "
                    f"(SELECT MAX(id) FROM {table.name}) IS NOT NULL)"
                ))
    logger.info("Visszaállítás kész (%s sor).", sum(len(r) for r in backup["tables"].values()))


def verify_restore(engine: Engine, backup: dict) -> list[str]:
    """A visszaállított adatbázis ellenőrzése a mentéssel szemben.

    :returns: a talált eltérések listája (üres = rendben).
    """
    problems: list[str] = []
    target = export_tables(engine)
    for name, rows in backup["tables"].items():
        if name == MaintenanceProbe.__tablename__:
            continue  # a próbaírások nem alkalmazási adatok
        if target.get(name) != rows:
            problems.append(f"Eltérő tartalom a(z) {name} táblában "
                            f"({len(rows)} várt, {len(target.get(name, []))} talált sor).")
    problems += [f"Hibás kapcsolat: {o}" for o in find_orphans(target)]
    try:
        if settlements_from_tables(target) != settlements_from_tables(backup["tables"]):
            problems.append("A feldolgozási szabály (elszámolás) eredménye eltér.")
    except Exception as exc:  # noqa: BLE001 - minden hiba eltérésnek számít
        problems.append(f"A szabály nem számolható újra: {exc}")
    problems += _check_id_generation(engine, backup)
    return problems


def _check_id_generation(engine: Engine, backup: dict) -> list[str]:
    """Az új rekordok azonosítója nem ütközhet a visszaállítottakkal."""
    problems = []
    if engine.dialect.name == "postgresql":
        with engine.connect() as conn:
            for table in Base.metadata.sorted_tables:
                max_id = backup["max_ids"].get(table.name, 0)
                seq = conn.scalar(text(f"SELECT pg_get_serial_sequence('{table.name}', 'id')"))
                last = conn.execute(text(f"SELECT last_value, is_called FROM {seq}")).one()
                next_id = last[0] + 1 if last[1] else last[0]
                if next_id <= max_id:
                    problems.append(f"Azonosító-ütközés: {table.name} következő id={next_id}, "
                                    f"max={max_id}")
    # Valódi próbabeszúrás, visszagörgetve
    with Session(engine) as session:
        probe = MaintenanceProbe(run_id="id-check")
        session.add(probe)
        session.flush()
        if probe.id <= backup["max_ids"].get(MaintenanceProbe.__tablename__, 0):
            problems.append("A próbabeszúrás azonosítója ütközik.")
        session.rollback()
    return problems


def probe_write(engine: Engine, run_id: str) -> int:
    """Ellenőrzött próbaírás az új adatbázisba (írhatóság igazolása)."""
    with Session(engine) as session:
        probe = MaintenanceProbe(run_id=run_id)
        session.add(probe)
        session.commit()
        stored = session.get(MaintenanceProbe, probe.id)
        if stored is None or stored.run_id != run_id:
            raise BackupError("A próbaírás nem olvasható vissza.")
        return probe.id
