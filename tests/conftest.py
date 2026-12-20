"""Közös tesztelőkészítés: elkülönített, újra létrehozható tesztadatbázis.

A tesztadatbázis címe a ``TEST_DATABASE_URL`` (CI-ben Postgres-szolgáltatás);
ha nincs megadva, ideiglenes SQLite fájl. A telepített rendszer adatbázisát
és titkait a tesztek soha nem használják.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="kozos_kassza_test_"))
TEST_DB_URL = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{(_TMP / 'test.db').as_posix()}"
# A backend importja előtt: a globális engine is a tesztadatbázisra mutasson.
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["READ_ONLY"] = "false"
for secret in ("RENDER_API_KEY", "RENDER_SERVICE_ID", "RENDER_POSTGRES_ID"):
    os.environ.pop(secret, None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.database import get_session, make_engine  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models import Base  # noqa: E402


@pytest.fixture()
def engine():
    """Minden teszt tiszta sémával indul."""
    eng = make_engine(TEST_DB_URL)
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture()
def db_session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def client(db_session_factory):
    """FastAPI TestClient a tesztadatbázisra irányított Session-függőséggel."""

    def override():
        session = db_session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_session] = override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
