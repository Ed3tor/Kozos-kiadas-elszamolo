"""Karbantartási döntések tiszta függvényekként (hálózat és fájl nélkül, tesztelhetők)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Collection, Literal, Mapping

RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True)
class CheckResult:
    """Az állapotellenőrzés eredménye."""

    action: Literal["none", "swap"]
    reason: str
    key: str | None = None


def parse_time(value: str | None) -> datetime | None:
    """Szolgáltatói időbélyeg UTC-re alakítva."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def decide_maintenance(
    postgres: Mapping[str, Any] | None,
    now: datetime,
    *,
    expiry_threshold: timedelta,
    maintenance_at: datetime | None,
    completed_keys: Collection[str],
    error: str | None = None,
) -> CheckResult:
    """Kell-e példánycsere?

    - Kapcsolódási vagy lekérdezési hiba **nem** indokol cserét.
    - Csere oka: elérkezett a konfigurált karbantartási időpont, vagy a
      lejárat a küszöbön belül van. Minden időpont UTC-ben hasonlítva.
    - Egy már teljesített karbantartási kérés (azonos kulcs) nem indít
      ismételt cserét.
    """
    if now.tzinfo is None:
        raise ValueError("A 'now' időpontnak időzónát kell tartalmaznia.")
    if error is not None or postgres is None:
        return CheckResult("none", f"Állapotlekérdezés sikertelen ({error}); ez nem ok a cserére.")
    pg_id = postgres.get("id", "?")
    status = postgres.get("status")
    if status != "available":
        return CheckResult("none", f"A példány állapota '{status}', csere nem indul automatikusan.")

    key: str | None = None
    reason = ""
    expires_at = parse_time(postgres.get("expiresAt"))
    if maintenance_at is not None and now >= maintenance_at:
        # A tervezett karbantartás kulcsa nem tartalmazza a példányt: a csere után
        # az új példányra ugyanez a (már teljesített) kérés nem indíthat újabb cserét.
        key = f"planned:{maintenance_at.isoformat()}"
        reason = f"Tervezett karbantartás ideje elérkezett ({maintenance_at.isoformat()})."
    elif expires_at is not None and expires_at - now <= expiry_threshold:
        key = f"{pg_id}:expiry:{expires_at.isoformat()}"
        reason = f"Közelgő lejárat: {expires_at.isoformat()}."

    if key is None:
        left = f"lejárat: {expires_at.isoformat()}" if expires_at else "nincs lejárati adat"
        return CheckResult("none", f"Nincs teendő ({left}).")
    if key in completed_keys:
        return CheckResult("none", f"Ez a karbantartás már teljesült ({key}).")
    return CheckResult("swap", reason, key)


def is_retryable(status_code: int | None) -> bool:
    """Átmeneti hiba-e (``None`` = hálózati hiba / időtúllépés)."""
    return status_code is None or status_code in RETRYABLE_STATUS


def retry_delay(attempt: int, base: float, retry_after: str | None = None) -> float:
    """Várakozási idő a következő próbálkozás előtt (Retry-After vagy exponenciális)."""
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass
    return base * (2 ** (attempt - 1))


def reconcile_creation(found_ids: list[str]) -> Literal["adopt", "create", "abort"]:
    """Bizonytalan létrehozás után: a futás egyedi nevén talált példányok alapján döntés.

    - pontosan egy → az már a mi példányunk, átvesszük;
    - nulla → nem jött létre, létrehozható;
    - több → feloldhatatlan bizonytalanság, leállás.
    """
    if len(found_ids) == 1:
        return "adopt"
    if not found_ids:
        return "create"
    return "abort"
