"""Tartós futási állapot (JSON) és folyamatzár a vezérlőhöz.

Az állapot a cserélendő adatbázistól és a backendtől független helyi
fájlban van, így megszakadt futás után folytatható.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil

logger = logging.getLogger("maintenance.state")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class SwapRun:
    """Egy cserefutás nyilvántartása."""

    run_id: str
    reason: str
    key: str
    source_id: str
    started_at: str = field(default_factory=now_iso)
    status: str = "running"  # running | failed | switched | completed
    steps: dict[str, str] = field(default_factory=dict)  # lépés → befejezés ideje
    backup_path: str | None = None
    recovery_backup: str | None = None
    new_postgres_name: str | None = None
    new_postgres_id: str | None = None
    create_requested: bool = False
    last_error: str | None = None


@dataclass
class ControllerState:
    """A vezérlő teljes tartós állapota."""

    active_postgres_id: str | None = None
    completed_keys: list[str] = field(default_factory=list)
    current_run: SwapRun | None = None
    history: list[dict[str, Any]] = field(default_factory=list)


class StateStore:
    """Állapot betöltése és atomikus mentése."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> ControllerState:
        if not self.path.exists():
            return ControllerState()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        run = raw.get("current_run")
        return ControllerState(
            active_postgres_id=raw.get("active_postgres_id"),
            completed_keys=list(raw.get("completed_keys", [])),
            current_run=SwapRun(**run) if run else None,
            history=list(raw.get("history", [])),
        )

    def save(self, state: ControllerState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = asdict(state)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


class LockError(RuntimeError):
    """Már fut egy másik példány."""


class ProcessLock:
    """Fájlalapú zár: egyszerre csak egy ütemező / egy csere futhat.

    Ha a zárfájlban szereplő folyamat már nem él, a zár elavult, és
    naplózás mellett átvehető.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._held = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                pid = int(self.path.read_text().strip() or 0)
            except ValueError:
                pid = 0
            if pid and pid != os.getpid() and psutil.pid_exists(pid):
                raise LockError(f"Már fut egy példány (pid={pid}, zár: {self.path}).")
            logger.warning("Elavult zár átvéve: %s (pid=%s)", self.path, pid)
            self.path.unlink(missing_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w") as fh:
            fh.write(str(os.getpid()))
        self._held = True

    def release(self) -> None:
        if self._held:
            self.path.unlink(missing_ok=True)
            self._held = False

    def __enter__(self) -> ProcessLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()
