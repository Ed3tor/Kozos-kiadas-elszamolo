"""Környezetfüggő beállítások (környezeti változókból vagy .env fájlból)."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def normalize_database_url(url: str) -> str:
    """A Render ``postgres://`` / ``postgresql://`` címét psycopg 3 illesztőre fordítja."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _bool(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """A backend beállításai."""

    database_url: str
    read_only: bool
    log_level: str


def get_settings() -> Settings:
    """Beállítások beolvasása a környezetből."""
    return Settings(
        database_url=normalize_database_url(
            os.getenv("DATABASE_URL", "sqlite:///./local.db")
        ),
        read_only=_bool(os.getenv("READ_ONLY")),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
    )
