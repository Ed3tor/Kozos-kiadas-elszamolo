"""A karbantartó vezérlőprogram belépési pontja.

Parancsok (a projekt gyökeréből)::

    python -m maintenance status              # állapot és utolsó futás
    python -m maintenance owners              # munkaterület-azonosítók (RENDER_OWNER_ID)
    python -m maintenance check               # egyszeri aszinkron állapotellenőrzés
    python -m maintenance scheduler           # időzített ellenőrzés (APScheduler)
    python -m maintenance swap --approve <dpg-id>          # kézi csere engedéllyel
    python -m maintenance resume              # megszakadt futás folytatása
    python -m maintenance backup              # mentés az aktív példányról (írástiltás nélkül!)
    python -m maintenance verify-backup <fájl>  # mentés próbavisszaállítása a helyi DB-be
    python -m maintenance recover --backup <fájl> --approve-recovery <dpg-id>
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from backend.database import make_engine
from maintenance.backup import create_backup, load_backup, restore_backup, verify_restore
from maintenance.config import MaintenanceSettings
from maintenance.controller import SwapAborted, SwapController
from maintenance.decisions import decide_maintenance
from maintenance.render_client import RenderApiError, RenderClient
from maintenance.state import LockError, ProcessLock, StateStore

logger = logging.getLogger("maintenance")


def setup_logging(settings: MaintenanceSettings) -> None:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    file_handler = RotatingFileHandler(settings.log_dir / "maintenance.log",
                                       maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers = [console, file_handler]
    logging.getLogger("httpx").setLevel(logging.WARNING)  # ne naplózza az URL-eket feleslegesen


def make_client(settings: MaintenanceSettings) -> RenderClient:
    return RenderClient(settings.render_api_key, timeout=settings.http_timeout)


async def check_once(settings: MaintenanceSettings, *, allow_swap: bool) -> None:
    """Egy aszinkron állapotellenőrzés; szükség és engedély esetén csere."""
    store = StateStore(settings.state_dir / "state.json")
    async with make_client(settings) as client:
        controller = SwapController(settings, client, store)
        source_id = controller.active_source_id
        postgres, error = None, None
        try:
            postgres = await client.get_postgres(source_id)
        except RenderApiError as exc:
            error = str(exc)
        now = datetime.now(timezone.utc)
        result = decide_maintenance(
            postgres, now,
            expiry_threshold=settings.expiry_threshold,
            maintenance_at=settings.maintenance_at,
            completed_keys=controller.state.completed_keys,
            error=error,
        )
        logger.info("Ellenőrzés (%s): status=%s, expiresAt=%s → %s: %s", source_id,
                    postgres.get("status") if postgres else "?",
                    postgres.get("expiresAt") if postgres else "?",
                    result.action, result.reason)
        if result.action != "swap":
            return
        run = controller.state.current_run
        if run and run.status not in ("completed",):
            logger.warning("Félbemaradt futás (%s, %s) – automatikus csere nem indul; "
                           "'resume' szükséges.", run.run_id, run.status)
            return
        if not allow_swap or settings.approved_source_id != source_id:
            logger.warning("Csere szükséges, de nincs engedélyezve erre a példányra "
                           "(APPROVED_SOURCE_ID=%s).", settings.approved_source_id or "-")
            return
        with ProcessLock(settings.state_dir / "swap.lock"):
            controller.start(result.reason, result.key)
            await controller.run()


async def run_scheduler(settings: MaintenanceSettings, *, allow_swap: bool) -> None:
    """Időzített ellenőrzés; egyszerre csak egy ütemező futhat (zárfájl)."""
    with ProcessLock(settings.state_dir / "scheduler.lock"):
        scheduler = AsyncIOScheduler(timezone="UTC")

        async def job() -> None:
            try:
                await check_once(settings, allow_swap=allow_swap)
            except (SwapAborted, LockError) as exc:
                logger.error("Csere leállt: %s", exc)
            except Exception:  # noqa: BLE001 - az ütemező ne álljon le
                logger.exception("Váratlan hiba az ellenőrzésben")

        scheduler.add_job(job, "interval", minutes=settings.check_interval_minutes,
                          next_run_time=datetime.now(timezone.utc),
                          max_instances=1, coalesce=True, id="db-check")
        scheduler.start()
        logger.info("Ütemező fut: %d percenként (csere engedélyezve: %s). Leállítás: Ctrl+C",
                    settings.check_interval_minutes, allow_swap)
        try:
            await asyncio.Event().wait()
        finally:
            scheduler.shutdown(wait=False)


async def manual_swap(settings: MaintenanceSettings, approve: str, reason: str) -> None:
    store = StateStore(settings.state_dir / "state.json")
    async with make_client(settings) as client:
        controller = SwapController(settings, client, store)
        if approve != controller.active_source_id:
            raise SwapAborted(f"Az --approve értéke ({approve}) nem az aktív példány "
                              f"({controller.active_source_id}).")
        with ProcessLock(settings.state_dir / "swap.lock"):
            key = f"{approve}:manual:{datetime.now(timezone.utc).isoformat()}"
            controller.start(reason, key)
            await controller.run()


async def recover(settings: MaintenanceSettings, backup_path: str, approve: str) -> None:
    """Külön engedélyezett helyreállítás korábbi, ellenőrzött mentésből."""
    backup = load_backup(backup_path)
    store = StateStore(settings.state_dir / "state.json")
    async with make_client(settings) as client:
        controller = SwapController(settings, client, store)
        if approve != controller.active_source_id:
            raise SwapAborted("Az --approve-recovery értéke nem az aktív (elveszett) példány.")
        logger.warning("Helyreállítás a(z) %s mentésből (készült %s, forrás %s).",
                       backup_path, backup["created_at"], backup["source_id"])
        with ProcessLock(settings.state_dir / "swap.lock"):
            key = f"{approve}:recovery:{backup['created_at']}"
            controller.start("helyreállítás mentésből", key, recovery_backup=backup_path)
            await controller.run()


async def resume(settings: MaintenanceSettings) -> None:
    store = StateStore(settings.state_dir / "state.json")
    async with make_client(settings) as client:
        controller = SwapController(settings, client, store)
        run = controller.state.current_run
        if run is None or run.status == "completed":
            logger.info("Nincs folytatandó futás.")
            return
        logger.info("Folytatás: run=%s, kész lépések: %s", run.run_id, list(run.steps))
        with ProcessLock(settings.state_dir / "swap.lock"):
            await controller.run()


async def backup_now(settings: MaintenanceSettings) -> None:
    store = StateStore(settings.state_dir / "state.json")
    async with make_client(settings) as client:
        controller = SwapController(settings, client, store)
        source = controller.active_source_id
        info = await client.connection_info(source)
    engine = make_engine(info["externalConnectionString"])
    try:
        path = create_backup(engine, source, settings.backup_dir)
    finally:
        engine.dispose()
    logger.info("Mentés: %s", path)


def verify_backup_file(settings: MaintenanceSettings, path: str) -> int:
    backup = load_backup(path)
    engine = make_engine(settings.verify_database_url)
    try:
        restore_backup(engine, backup, allow_clean=True)
        problems = verify_restore(engine, backup)
    finally:
        engine.dispose()
    for p in problems:
        logger.error("Eltérés: %s", p)
    logger.info("Próbavisszaállítás %s", "HIBÁS" if problems else "rendben")
    return 1 if problems else 0


async def show_owners(settings: MaintenanceSettings) -> None:
    """A kulccsal elérhető munkaterületek azonosítója (a RENDER_OWNER_ID-hez)."""
    async with make_client(settings) as client:
        for owner in await client.list_owners():
            print(f"{owner['id']}  {owner['name']}  ({owner['type']})")


def show_status(settings: MaintenanceSettings) -> None:
    state = StateStore(settings.state_dir / "state.json").load()
    print(f"Aktív példány: {state.active_postgres_id or settings.initial_postgres_id}")
    print(f"Teljesített karbantartások: {len(state.completed_keys)}")
    run = state.current_run
    if run:
        print(f"Utolsó futás: {run.run_id} [{run.status}] ok: {run.reason}")
        print(f"  kész lépések: {', '.join(run.steps) or '-'}")
        if run.last_error:
            print(f"  hiba: {run.last_error}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m maintenance", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("owners")
    p_check = sub.add_parser("check")
    p_check.add_argument("--allow-swap", action="store_true")
    p_sched = sub.add_parser("scheduler")
    p_sched.add_argument("--allow-swap", action="store_true",
                         help="Szükség esetén a csere is induljon (APPROVED_SOURCE_ID-vel együtt).")
    p_swap = sub.add_parser("swap")
    p_swap.add_argument("--approve", required=True, help="A cserélendő példány azonosítója")
    p_swap.add_argument("--reason", default="kézi karbantartás")
    sub.add_parser("resume")
    sub.add_parser("backup")
    p_verify = sub.add_parser("verify-backup")
    p_verify.add_argument("path")
    p_rec = sub.add_parser("recover")
    p_rec.add_argument("--backup", required=True)
    p_rec.add_argument("--approve-recovery", required=True)
    args = parser.parse_args(argv)

    settings = MaintenanceSettings.from_env()
    setup_logging(settings)
    try:
        if args.cmd == "status":
            show_status(settings)
        elif args.cmd == "owners":
            asyncio.run(show_owners(settings))
        elif args.cmd == "check":
            asyncio.run(check_once(settings, allow_swap=args.allow_swap))
        elif args.cmd == "scheduler":
            asyncio.run(run_scheduler(settings, allow_swap=args.allow_swap))
        elif args.cmd == "swap":
            asyncio.run(manual_swap(settings, args.approve, args.reason))
        elif args.cmd == "resume":
            asyncio.run(resume(settings))
        elif args.cmd == "backup":
            asyncio.run(backup_now(settings))
        elif args.cmd == "verify-backup":
            return verify_backup_file(settings, args.path)
        elif args.cmd == "recover":
            asyncio.run(recover(settings, args.backup, args.approve_recovery))
    except KeyboardInterrupt:
        logger.info("Leállítva.")
    except (SwapAborted, LockError, RenderApiError) as exc:
        logger.error("Leállás: %s", exc)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
