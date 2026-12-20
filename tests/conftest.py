"""Közös tesztkörnyezet.

A tesztek soha nem a telepített rendszer adatbázisát használják: alapból egy
ideiglenes SQLite-fájlt, CI-ben a ``TEST_DATABASE_URL`` által megadott, helyben
indított PostgreSQL-szolgáltatást. Minden teszt tiszta sémával indul.
"""
from __future__ import annotations

import os

# a backend importja előtt: ne nyúljon valódi adatbázishoz és ne legyen karbantartás
os.environ["DATABASE_URL"] = "sqlite:///./__never_used__.db"
os.environ["CREATE_TABLES_ON_STARTUP"] = "false"
os.environ["MAINTENANCE_MODE"] = "false"
os.environ["ADMIN_TOKEN"] = "test-admin-token"

from collections.abc import Iterator  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import Engine  # noqa: E402

from backend.database import Base, make_engine  # noqa: E402
from backend import models  # noqa: E402,F401


def _test_url(tmp_path: Path, name: str) -> str:
    base = os.environ.get("TEST_DATABASE_URL")
    if base:
        return base
    return f"sqlite:///{tmp_path / name}"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    """Újra létrehozott, üres tesztadatbázis."""
    eng = make_engine(_test_url(tmp_path, "test.db"))
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture
def second_engine(tmp_path: Path) -> Iterator[Engine]:
    """Második, üres adatbázis (visszaállítási célnak). Mindig külön SQLite-fájl."""
    eng = make_engine(f"sqlite:///{tmp_path / 'restore_target.db'}")
    yield eng
    eng.dispose()
