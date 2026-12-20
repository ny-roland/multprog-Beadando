"""Tartós futási állapot és fájlzár – a cserélendő adatbázistól független, helyi fájlokban."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("maintenance.state")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class LockError(Exception):
    """Már fut egy másik vezérlő/csere."""


def pid_alive(pid: int) -> bool:
    """Él-e még a megadott folyamat (Linux/macOS és Windows)."""
    if os.name == "nt":
        # Windows-on az os.kill(pid, 0) nem ellenőrzés, hanem leállítás lenne (WinError 87)
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        kernel32.CloseHandle(handle)
        return exit_code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class FileLock:
    """Egyszerű, folyamatazonosítós kizárózár (egy gépen egyszerre egy csere / ütemező)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if self._holder_alive():
                raise LockError(f"A zár foglalt: {self.path} (pid {self._holder_pid()})") from None
            logger.warning("Elárvult zár eltávolítva: %s", self.path)
            self.path.unlink(missing_ok=True)
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))

    def release(self) -> None:
        if self._holder_pid() == os.getpid():
            self.path.unlink(missing_ok=True)

    def _holder_pid(self) -> int | None:
        try:
            return int(self.path.read_text().strip())
        except (OSError, ValueError):
            return None

    def _holder_alive(self) -> bool:
        pid = self._holder_pid()
        if pid is None:
            return False
        return pid_alive(pid)

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


class StateStore:
    """JSON-állapotfájl atomikus írással.

    Szerkezet::

        {
          "active_postgres_id": "dpg-...",     # az aktuálisan aktív példány
          "completed_requests": ["2026-12-a"], # teljesített karbantartási kérések
          "current_run": {...} | null,         # folyamatban lévő / megszakadt csere
          "runs": [...],                       # lezárt futások összefoglalója
          "last_check": {...}
        }
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"active_postgres_id": None, "completed_requests": [], "current_run": None,
                    "runs": [], "last_check": None}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
