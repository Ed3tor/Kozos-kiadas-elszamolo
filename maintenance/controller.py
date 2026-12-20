"""A példánycsere vezérlése: lépésenként, tartós állapottal, folytathatóan.

A csere lépései (6.3. szakasz, egy aktív ingyenes példányra korlátozott csomag):

1. ``preflight``            – azonosítók, jogosultság, kvóta, mentési hely, engedélyek
2. ``enable_read_only``     – READ_ONLY=true a backenden, újratelepítés, megvárás
3. ``final_backup``         – végső mentés a forrásról (vagy engedélyezett helyreállító mentés)
4. ``verify_backup_locally`` – próbavisszaállítás és ellenőrzés elkülönített helyi adatbázisban
5. ``delete_old_instance``  – a régi példány törlése (csak konkrét törlési engedéllyel)
6. ``create_new_instance``  – új példány létrehozása (bizonytalan létrehozás egyeztetésével)
7. ``wait_new_available``   – időkorlátos várakozás a használhatóságra
8. ``restore_to_new``       – visszaállítás és ellenőrzés az új példányon
9. ``switch_backend``       – DATABASE_URL átírása, újratelepítés
10. ``post_verify``         – olvasó végpontok összevetése, írástiltás és próbaírás ellenőrzése
11. ``finish``              – új aktív példány és siker rögzítése, majd READ_ONLY feloldása
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

from backend.database import make_engine
from core.snapshot import settlements_from_tables
from maintenance.backup import (
    BackupError,
    create_backup,
    load_backup,
    probe_write,
    restore_backup,
    verify_restore,
)
from maintenance.config import MaintenanceSettings
from maintenance.decisions import reconcile_creation
from maintenance.render_client import RenderApiError, RenderClient, wait_until
from maintenance.state import ControllerState, StateStore, SwapRun, now_iso

logger = logging.getLogger("maintenance.controller")

STEPS = [
    "preflight",
    "enable_read_only",
    "final_backup",
    "verify_backup_locally",
    "delete_old_instance",
    "create_new_instance",
    "wait_new_available",
    "restore_to_new",
    "switch_backend",
    "post_verify",
    "finish",
]


class SwapAborted(RuntimeError):
    """A csere biztonsági okból leállt; a karbantartási mód érvényben marad."""


class SwapController:
    """Egy adatbázis-példánycsere végrehajtója."""

    def __init__(self, settings: MaintenanceSettings, client: RenderClient,
                 store: StateStore, *, poll_interval: float = 10.0) -> None:
        self.s = settings
        self.client = client
        self.store = store
        self.state: ControllerState = store.load()
        self.poll_interval = poll_interval

    # --- életciklus ------------------------------------------------------------
    @property
    def active_source_id(self) -> str:
        return self.state.active_postgres_id or self.s.initial_postgres_id

    def start(self, reason: str, key: str, *, recovery_backup: str | None = None) -> SwapRun:
        """Új futás nyilvántartásba vétele (ha nincs félbemaradt futás)."""
        if self.state.current_run and self.state.current_run.status not in ("completed",):
            raise SwapAborted(
                f"Félbemaradt futás van ({self.state.current_run.run_id}); "
                "használd a 'resume' parancsot."
            )
        run_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
        run = SwapRun(run_id=run_id, reason=reason, key=key, source_id=self.active_source_id,
                      recovery_backup=recovery_backup)
        run.new_postgres_name = f"{self.s.new_db_name_prefix}-{run_id}"
        self.state.current_run = run
        self._save()
        logger.info("Csere indul: run=%s, forrás=%s, ok=%s", run_id, run.source_id, reason)
        return run

    async def run(self) -> None:
        """A (folytatandó) futás hátralévő lépéseinek végrehajtása."""
        run = self.state.current_run
        if run is None:
            raise SwapAborted("Nincs folyamatban lévő futás.")
        run.status = "running"
        for step in STEPS:
            if step in run.steps:
                logger.info("[%s] már kész (%s), kihagyva", step, run.steps[step])
                continue
            logger.info("[%s] indul", step)
            try:
                await getattr(self, f"step_{step}")(run)
            except Exception as exc:
                run.status = "failed"
                run.last_error = f"{step}: {exc}"
                self._save()
                logger.error("[%s] SIKERTELEN: %s – a karbantartási mód érvényben marad; "
                             "javítás után: python -m maintenance resume", step, exc)
                raise
            run.steps[step] = now_iso()
            self._save()
            logger.info("[%s] kész", step)

    def _save(self) -> None:
        self.store.save(self.state)

    # --- segédek ---------------------------------------------------------------------
    async def _deploy_and_wait(self, label: str) -> None:
        deploy = await self.client.trigger_deploy(self.s.service_id)
        deploy_id = deploy.get("id")
        if not deploy_id:
            deploy_id = (await self.client.list_deploys(self.s.service_id))[0]["id"]
        logger.info("Újratelepítés (%s) elindítva: %s", label, deploy_id)
        failed = {"build_failed", "update_failed", "canceled", "pre_deploy_failed", "deactivated"}

        async def is_live() -> bool:
            status = (await self.client.get_deploy(self.s.service_id, deploy_id)).get("status")
            if status in failed:
                raise SwapAborted(f"Az újratelepítés sikertelen: {status}")
            return status == "live"

        await wait_until(is_live, timeout=self.s.wait_timeout.total_seconds(),
                         interval=self.poll_interval, what=f"telepítés ({label})")

    async def _backend_get(self, path: str) -> httpx.Response:
        async with httpx.AsyncClient(timeout=60) as http:
            for attempt in range(1, 6):
                try:
                    resp = await http.get(f"{self.s.backend_public_url}{path}")
                    if resp.status_code < 500:
                        return resp
                except httpx.TransportError:
                    pass
                logger.info("Backend még nem válaszol (%s), %d. próba", path, attempt)
                await asyncio.sleep(self.poll_interval)
        raise SwapAborted(f"A backend nem válaszol: {path}")

    async def _connection_url(self, postgres_id: str, *, internal: bool = False) -> str:
        info = await self.client.connection_info(postgres_id)
        return info["internalConnectionString" if internal else "externalConnectionString"]

    # --- lépések --------------------------------------------------------------------
    async def step_preflight(self, run: SwapRun) -> None:
        missing = self.s.missing()
        if missing:
            raise SwapAborted(f"Hiányzó beállítások: {', '.join(missing)}")
        if self.s.approved_source_id != run.source_id:
            raise SwapAborted(
                f"Nincs előzetes engedély a(z) {run.source_id} cseréjére "
                "(APPROVED_SOURCE_ID)."
            )
        owners = {o["id"] for o in await self.client.list_owners()}
        if self.s.owner_id not in owners:
            raise SwapAborted("A megadott munkaterület (RENDER_OWNER_ID) nem érhető el a kulccsal.")
        service = await self.client.get_service(self.s.service_id)
        if service.get("ownerId") not in (None, self.s.owner_id):
            raise SwapAborted("A backend szolgáltatás másik munkaterülethez tartozik.")
        if not run.recovery_backup:
            source = await self.client.get_postgres(run.source_id)
            if source.get("status") != "available":
                raise SwapAborted(f"A forrás nem elérhető ({source.get('status')}); "
                                  "csak engedélyezett helyreállítás lehetséges.")
            if source.get("owner", {}).get("id", self.s.owner_id) != self.s.owner_id:
                raise SwapAborted("A forrás másik munkaterülethez tartozik.")
        existing = await self.client.list_postgres(owner_id=self.s.owner_id)
        free_active = [p for p in existing if p.get("plan") == "free"]
        if self.s.new_db_plan == "free" and len(free_active) >= 1:
            logger.info("Kvóta: %d aktív ingyenes példány → egypéldányos csereútvonal "
                        "(előbb helyi próbavisszaállítás, aztán törlés).", len(free_active))
            if not self.s.verify_database_url:
                raise SwapAborted("Egypéldányos útvonalhoz VERIFY_DATABASE_URL szükséges.")
            if self.s.approved_delete_id != run.source_id:
                raise SwapAborted(f"Nincs törlési engedély a(z) {run.source_id} példányra "
                                  "(APPROVED_DELETE_ID).")
        self.s.backup_dir.mkdir(parents=True, exist_ok=True)
        probe = self.s.backup_dir / ".write_test"
        probe.write_text("ok")
        probe.unlink()
        logger.info("Előfeltételek rendben. Új példány: plan=%s, régió=%s, verzió=%s, név=%s",
                    self.s.new_db_plan, self.s.new_db_region, self.s.new_db_version,
                    run.new_postgres_name)

    async def step_enable_read_only(self, run: SwapRun) -> None:
        await self.client.set_env_var(self.s.service_id, "READ_ONLY", "true")
        await self._deploy_and_wait("írástiltás")
        health = (await self._backend_get("/health")).json()
        if not health.get("read_only"):
            raise SwapAborted("A backend nem jelez írástiltást az újratelepítés után.")
        # A régi példány a telepítés élesedésekor leáll, így a folyamatban lévő
        # írások addigra befejeződtek.
        logger.info("Írástiltás érvényben.")

    async def step_final_backup(self, run: SwapRun) -> None:
        if run.recovery_backup:
            backup = load_backup(run.recovery_backup)
            run.backup_path = run.recovery_backup
            logger.warning("HELYREÁLLÍTÁS korábbi mentésből: %s (készült: %s). Az ezután "
                           "történt változások hiányozhatnak!", run.recovery_backup,
                           backup["created_at"])
            return
        engine = make_engine(await self._connection_url(run.source_id))
        try:
            path = create_backup(engine, run.source_id, self.s.backup_dir)
        finally:
            engine.dispose()
        load_backup(path)  # azonnali épségellenőrzés
        run.backup_path = str(path)

    async def step_verify_backup_locally(self, run: SwapRun) -> None:
        backup = load_backup(run.backup_path)
        engine = make_engine(self.s.verify_database_url)
        try:
            # A helyi ellenőrző adatbázis a vezérlő saját, kijelölt célja.
            restore_backup(engine, backup, allow_clean=True)
            problems = verify_restore(engine, backup)
        finally:
            engine.dispose()
        if problems:
            raise SwapAborted("Helyi próbavisszaállítás hibás: " + "; ".join(problems))
        logger.info("Helyi próbavisszaállítás ellenőrizve: %s", _summary(backup))

    async def step_delete_old_instance(self, run: SwapRun) -> None:
        if self.s.approved_delete_id != run.source_id:
            raise SwapAborted(f"Nincs törlési engedély: {run.source_id}")
        try:
            await self.client.delete_postgres(run.source_id)
            logger.info("Régi példány törlése kérve: %s", run.source_id)
        except RenderApiError as exc:
            if exc.status != 404:
                raise
            logger.info("A régi példány már nem létezik: %s", run.source_id)

        async def gone() -> bool:
            try:
                await self.client.get_postgres(run.source_id)
                return False
            except RenderApiError as exc:
                if exc.status == 404:
                    return True
                raise

        await wait_until(gone, timeout=self.s.wait_timeout.total_seconds(),
                         interval=self.poll_interval, what="régi példány törlése")
        logger.info("Régi példány törölve: %s", run.source_id)

    async def step_create_new_instance(self, run: SwapRun) -> None:
        if run.new_postgres_id:
            return
        if run.create_requested:
            # Megszakadt futás folytatása: lehet, hogy már létrejött.
            found = await self.client.list_postgres(name=run.new_postgres_name,
                                                    owner_id=self.s.owner_id)
            decision = reconcile_creation([p["id"] for p in found])
            logger.info("Bizonytalan létrehozás egyeztetése: %s (%d találat)",
                        decision, len(found))
            if decision == "adopt":
                run.new_postgres_id = found[0]["id"]
                return
            if decision == "abort":
                raise SwapAborted("Több példány is a futás nevén; kézi ellenőrzés szükséges.")
        body = {
            "name": run.new_postgres_name,
            "ownerId": self.s.owner_id,
            "plan": self.s.new_db_plan,
            "region": self.s.new_db_region,
            "version": self.s.new_db_version,
            "databaseName": self.s.new_db_database_name,
            "databaseUser": self.s.new_db_user,
            "ipAllowList": [{"cidrBlock": self.s.new_db_ip_allow,
                             "description": "karbantarto"}],
        }
        run.create_requested = True
        self._save()  # a kérés előtt rögzítjük, hogy összeomlás után is egyeztessünk
        try:
            created = await self.client.create_postgres(body)
        except RenderApiError as exc:
            if not exc.uncertain:
                run.create_requested = False
                raise
            logger.warning("Bizonytalan létrehozás (%s), egyeztetés…", exc)
            found = await self.client.list_postgres(name=run.new_postgres_name,
                                                    owner_id=self.s.owner_id)
            decision = reconcile_creation([p["id"] for p in found])
            if decision == "adopt":
                run.new_postgres_id = found[0]["id"]
                logger.info("A példány mégis létrejött: %s", run.new_postgres_id)
                return
            raise SwapAborted(
                f"Nem állapítható meg biztosan a létrehozás ({decision}); leállás. "
                "Később a 'resume' újra egyeztet."
            ) from exc
        run.new_postgres_id = created["id"]
        logger.info("Új példány létrehozva: %s", run.new_postgres_id)

    async def step_wait_new_available(self, run: SwapRun) -> None:
        async def available() -> bool:
            status = (await self.client.get_postgres(run.new_postgres_id)).get("status")
            if status in {"recovery_failed", "suspended"}:
                raise SwapAborted(f"Az új példány hibás állapotú: {status}")
            return status == "available"

        await wait_until(available, timeout=self.s.wait_timeout.total_seconds(),
                         interval=self.poll_interval, what="új példány elérhetősége")

    async def step_restore_to_new(self, run: SwapRun) -> None:
        backup = load_backup(run.backup_path)
        engine = make_engine(await self._connection_url(run.new_postgres_id))
        try:
            # A tisztítás csak a futás saját, nyilvántartott új példányát érinti.
            restore_backup(engine, backup, allow_clean=True)
            problems = verify_restore(engine, backup)
        finally:
            engine.dispose()
        if problems:
            raise SwapAborted("Visszaállítás az új példányra hibás: " + "; ".join(problems))
        logger.info("Új példány visszaállítva és ellenőrizve: %s", _summary(backup))

    async def step_switch_backend(self, run: SwapRun) -> None:
        url = await self._connection_url(run.new_postgres_id, internal=self.s.use_internal_url)
        await self.client.set_env_var(self.s.service_id, "DATABASE_URL", url)
        logger.info("DATABASE_URL átállítva az új példányra (%s).", run.new_postgres_id)
        await self._deploy_and_wait("átállás")

    async def step_post_verify(self, run: SwapRun) -> None:
        backup = load_backup(run.backup_path)
        tables = backup["tables"]
        groups = (await self._backend_get("/groups")).json()
        expected_groups = {(g["id"], g["name"]) for g in tables["groups"]}
        if {(g["id"], g["name"]) for g in groups} != expected_groups:
            raise SwapAborted("A backend /groups válasza eltér a mentéstől.")
        expected = settlements_from_tables(tables)
        for gid, transfers in expected.items():
            got = (await self._backend_get(f"/groups/{gid}/settlement")).json()
            got_t = [(t["from_member_id"], t["to_member_id"], t["amount_huf"]) for t in got]
            if got_t != transfers:
                raise SwapAborted(f"A(z) {gid}. csoport elszámolása eltér a mentéstől.")
            exp = (await self._backend_get(f"/groups/{gid}/expenses")).json()
            n_expected = sum(1 for e in tables["expenses"] if e["group_id"] == gid)
            if len(exp) != n_expected:
                raise SwapAborted(f"A(z) {gid}. csoport kiadásainak száma eltér.")
        health = (await self._backend_get("/health")).json()
        if not health.get("read_only") or not health.get("database"):
            raise SwapAborted(f"Váratlan backend-állapot: {health}")
        async with httpx.AsyncClient(timeout=60) as http:
            resp = await http.post(f"{self.s.backend_public_url}/groups",
                                   json={"name": f"tiltott-{run.run_id}"})
        if resp.status_code != 503:
            raise SwapAborted(f"Az írástiltás nem érvényes (POST → {resp.status_code}).")
        engine = make_engine(await self._connection_url(run.new_postgres_id))
        try:
            probe_id = probe_write(engine, run.run_id)
        finally:
            engine.dispose()
        logger.info("Utóellenőrzés rendben: %d csoport egyezik, írástiltás aktív, "
                    "próbaírás id=%s.", len(groups), probe_id)

    async def step_finish(self, run: SwapRun) -> None:
        if run.status != "switched":
            self.state.active_postgres_id = run.new_postgres_id
            if run.key not in self.state.completed_keys:
                self.state.completed_keys.append(run.key)
            run.status = "switched"
            self._save()
            logger.info("Új aktív példány rögzítve: %s", run.new_postgres_id)
        await self.client.set_env_var(self.s.service_id, "READ_ONLY", "false")
        await self._deploy_and_wait("karbantartás feloldása")
        run.status = "completed"
        self.state.history.append({"run_id": run.run_id, "from": run.source_id,
                                   "to": run.new_postgres_id, "key": run.key,
                                   "finished_at": now_iso(), "backup": run.backup_path})
        logger.info("CSERE SIKERES: %s → %s", run.source_id, run.new_postgres_id)


def _summary(backup: dict) -> str:
    counts = backup.get("row_counts", {})
    return ", ".join(f"{k}={v}" for k, v in counts.items())


def latest_backup(backup_dir: Path) -> Path | None:
    """A legutóbbi mentés elérési útja (vagy None)."""
    files = sorted(backup_dir.glob("backup_*.json"))
    return files[-1] if files else None
