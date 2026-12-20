"""Adatbázis-kapcsolat és Session-kezelés."""

from __future__ import annotations

from typing import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from backend.config import get_settings, normalize_database_url
from backend.models import Base


def make_engine(url: str) -> Engine:
    """Engine létrehozása; SQLite esetén bekapcsolja az idegen kulcsokat."""
    url = normalize_database_url(url)
    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _record):  # pragma: no cover - triviális
            dbapi_conn.execute("PRAGMA foreign_keys=ON")

        return engine
    return create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 10})


engine = make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db(target: Engine | None = None) -> None:
    """Hiányzó táblák létrehozása."""
    Base.metadata.create_all(target or engine)


def get_session() -> Iterator[Session]:
    """FastAPI-függőség: kérésenként egy Session, a végén lezárva."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
