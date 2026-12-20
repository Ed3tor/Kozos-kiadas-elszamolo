"""FastAPI-alkalmazás: REST-végpontok és hibakezelés.

Indítás helyben:  ``uvicorn backend.main:app --reload``
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.database import engine, get_session, init_db
from backend.schemas import (
    BalanceOut,
    ExpenseCreate,
    ExpenseOut,
    GroupCreate,
    GroupOut,
    MemberCreate,
    MemberOut,
    StatsOut,
    TransferOut,
)
from backend.services import ConflictError, ExpenseService, NotFoundError
from core.rules import SplitError

settings = get_settings()
logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("backend")

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Induláskor létrehozza a hiányzó táblákat."""
    try:
        init_db()
        logger.info("Backend elindult (read_only=%s)", settings.read_only)
    except SQLAlchemyError:
        logger.exception("Az adatbázis nem érhető el induláskor")
    yield


app = FastAPI(
    title="Közös Kassza API",
    description="Közös kiadások rögzítése, felosztása és elszámolása.",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def read_only_guard(request: Request, call_next):
    """Karbantartási módban (READ_ONLY=true) minden alkalmazási írás tiltott.

    A tiltás a szerveren érvényesül, nem csak a felületen, és az
    újratelepítés alatt is megmarad, mert környezeti változóból jön.
    """
    if settings.read_only and request.method in WRITE_METHODS:
        logger.warning("Írási kérés elutasítva karbantartás miatt: %s", request.url.path)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Karbantartás miatt az adatírás átmenetileg szünetel."},
            headers={"Retry-After": "600"},
        )
    return await call_next(request)


# --- hibakezelők ---------------------------------------------------------
@app.exception_handler(NotFoundError)
async def _not_found(_req: Request, exc: NotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(ConflictError)
async def _conflict(_req: Request, exc: ConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(SplitError)
async def _split_error(_req: Request, exc: SplitError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def _value_error(_req: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(SQLAlchemyError)
async def _db_error(_req: Request, exc: SQLAlchemyError) -> JSONResponse:
    logger.error("Adatbázis-hiba: %s", exc.__class__.__name__)
    return JSONResponse(status_code=503, content={"detail": "Az adatbázis átmenetileg nem érhető el."})


def get_service(session: Session = Depends(get_session)) -> ExpenseService:
    """Szolgáltatásobjektum kérésenként."""
    return ExpenseService(session)


# --- infrastruktúra --------------------------------------------------------
@app.get("/health", tags=["infra"])
def health() -> dict:
    """Állapotjelzés (nem számít alkalmazási végpontnak)."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_ok = True
    except SQLAlchemyError:
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "database": db_ok,
            "read_only": settings.read_only}


# --- alkalmazási végpontok -------------------------------------------------
@app.get("/groups", response_model=list[GroupOut], tags=["csoportok"])
def list_groups(service: ExpenseService = Depends(get_service)):
    return service.list_groups()


@app.post("/groups", response_model=GroupOut, status_code=201, tags=["csoportok"])
def create_group(body: GroupCreate, service: ExpenseService = Depends(get_service)):
    return service.create_group(body.name, body.members)


@app.get("/groups/{group_id}", response_model=GroupOut, tags=["csoportok"])
def get_group(group_id: int, service: ExpenseService = Depends(get_service)):
    return service.get_group(group_id)


@app.post("/groups/{group_id}/members", response_model=MemberOut, status_code=201,
          tags=["csoportok"])
def add_member(group_id: int, body: MemberCreate,
               service: ExpenseService = Depends(get_service)):
    return service.add_member(group_id, body.name)


@app.get("/groups/{group_id}/expenses", response_model=list[ExpenseOut], tags=["kiadások"])
def list_expenses(group_id: int, category: str | None = Query(default=None),
                  service: ExpenseService = Depends(get_service)):
    return service.list_expenses(group_id, category)


@app.post("/groups/{group_id}/expenses", response_model=ExpenseOut, status_code=201,
          tags=["kiadások"])
def add_expense(group_id: int, body: ExpenseCreate, response: Response,
                service: ExpenseService = Depends(get_service)):
    expense, created = service.add_expense(group_id, body)
    if not created:
        response.status_code = status.HTTP_200_OK
    return expense


@app.get("/groups/{group_id}/balances", response_model=list[BalanceOut], tags=["elszámolás"])
def balances(group_id: int, service: ExpenseService = Depends(get_service)):
    return service.balances(group_id)


@app.get("/groups/{group_id}/settlement", response_model=list[TransferOut],
         tags=["elszámolás"])
def settlement(group_id: int, service: ExpenseService = Depends(get_service)):
    return service.settlement(group_id)


@app.get("/groups/{group_id}/stats", response_model=StatsOut, tags=["elszámolás"])
def stats(group_id: int, service: ExpenseService = Depends(get_service)):
    return service.stats(group_id)
