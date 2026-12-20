"""Adatbázis-inicializálás: táblák létrehozása és fiktív mintaadatok betöltése.

Használat (a projekt gyökeréből)::

    python -m scripts.init_db            # csak ha még üres az adatbázis
    python -m scripts.init_db --url postgresql://...   # másik adatbázisba

A mintaadatok a ``data/seed.json`` fájlból jönnek, és ugyanazon a
szolgáltatásrétegen (és így ugyanazon a felosztási szabályon) mennek át,
mint a felületről felvett kiadások.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.database import engine as default_engine, make_engine
from backend.models import Base, Group
from backend.schemas import ExpenseCreate, ParticipantIn
from backend.services import ExpenseService

SEED_FILE = Path(__file__).resolve().parent.parent / "data" / "seed.json"
logger = logging.getLogger("init_db")


def load_seed(session: Session, seed: dict) -> int:
    """Mintaadatok betöltése; visszaadja a létrehozott kiadások számát."""
    service = ExpenseService(session)
    created = 0
    for g in seed["groups"]:
        group = service.create_group(g["name"], g["members"])
        ids = {m.name: m.id for m in group.members}
        for e in g["expenses"]:
            body = ExpenseCreate(
                payer_id=ids[e["payer"]],
                description=e["description"],
                category=e["category"],
                amount_huf=e["amount_huf"],
                split_mode=e["split_mode"],
                participants=[ParticipantIn(member_id=ids[n], value=v)
                              for n, v in e["participants"].items()],
                spent_on=date.fromisoformat(e["spent_on"]),
            )
            service.add_expense(group.id, body)
            created += 1
    return created


def main() -> None:
    logging.basicConfig(level="INFO", format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="Adatbázis URL (alapértelmezés: DATABASE_URL)")
    args = parser.parse_args()

    engine = make_engine(args.url) if args.url else default_engine
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        if session.scalar(select(func.count(Group.id))):
            logger.info("Az adatbázis már tartalmaz adatot, nincs betöltés.")
            return
        seed = json.loads(SEED_FILE.read_text(encoding="utf-8"))
        count = load_seed(session, seed)
        logger.info("Mintaadatok betöltve: %d kiadás.", count)


if __name__ == "__main__":
    main()
