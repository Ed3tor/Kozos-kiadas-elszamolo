"""A karbantartó program beállításai (környezeti változókból / .env-ből)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _parse_utc(value: str | None) -> datetime | None:
    """ISO 8601 időpont UTC-re alakítva (időzóna nélkül UTC-nek vesszük)."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class MaintenanceSettings:
    """A vezérlő minden beállítása egy helyen."""

    render_api_key: str
    owner_id: str
    service_id: str
    initial_postgres_id: str
    backend_public_url: str
    verify_database_url: str
    backup_dir: Path
    state_dir: Path
    log_dir: Path
    check_interval_minutes: int
    expiry_threshold: timedelta
    maintenance_at: datetime | None
    approved_source_id: str
    approved_delete_id: str
    new_db_plan: str
    new_db_region: str
    new_db_version: str
    new_db_name_prefix: str
    new_db_database_name: str
    new_db_user: str
    new_db_ip_allow: str
    use_internal_url: bool
    http_timeout: float
    wait_timeout: timedelta

    @classmethod
    def from_env(cls) -> MaintenanceSettings:
        env = os.getenv
        root = Path(env("MAINTENANCE_HOME", "."))
        return cls(
            render_api_key=env("RENDER_API_KEY", ""),
            owner_id=env("RENDER_OWNER_ID", ""),
            service_id=env("RENDER_SERVICE_ID", ""),
            initial_postgres_id=env("RENDER_POSTGRES_ID", ""),
            backend_public_url=env("BACKEND_PUBLIC_URL", "").rstrip("/"),
            verify_database_url=env("VERIFY_DATABASE_URL", ""),
            backup_dir=root / env("BACKUP_DIR", "backups"),
            state_dir=root / env("STATE_DIR", "maintenance_state"),
            log_dir=root / env("LOG_DIR", "logs"),
            check_interval_minutes=int(env("CHECK_INTERVAL_MINUTES", "15")),
            expiry_threshold=timedelta(days=float(env("EXPIRY_THRESHOLD_DAYS", "5"))),
            maintenance_at=_parse_utc(env("MAINTENANCE_AT")),
            approved_source_id=env("APPROVED_SOURCE_ID", ""),
            approved_delete_id=env("APPROVED_DELETE_ID", ""),
            new_db_plan=env("NEW_DB_PLAN", "free"),
            new_db_region=env("NEW_DB_REGION", "frankfurt"),
            new_db_version=env("NEW_DB_VERSION", "16"),
            new_db_name_prefix=env("NEW_DB_NAME_PREFIX", "kozos-kassza-db"),
            new_db_database_name=env("NEW_DB_DATABASE_NAME", "kozos_kassza"),
            new_db_user=env("NEW_DB_USER", "kozos_kassza"),
            new_db_ip_allow=env("NEW_DB_IP_ALLOW", "0.0.0.0/0"),
            use_internal_url=env("USE_INTERNAL_URL", "true").lower() == "true",
            http_timeout=float(env("HTTP_TIMEOUT_SECONDS", "20")),
            wait_timeout=timedelta(minutes=float(env("WAIT_TIMEOUT_MINUTES", "20"))),
        )

    def missing(self) -> list[str]:
        """A kötelező, de hiányzó beállítások nevei."""
        required = {
            "RENDER_API_KEY": self.render_api_key,
            "RENDER_OWNER_ID": self.owner_id,
            "RENDER_SERVICE_ID": self.service_id,
            "RENDER_POSTGRES_ID": self.initial_postgres_id,
            "BACKEND_PUBLIC_URL": self.backend_public_url,
        }
        return [k for k, v in required.items() if not v]
