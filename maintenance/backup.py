"""Mentés, visszaállítás és ellenőrzés (export–import JSON-ba, SQLAlchemy-vel).

A mentés tartalmazza:
* a táblák sorait elsődleges kulcs szerint rendezve (az azonosítók megmaradnak),
* az oszlopok adattípusát (a visszaállításkor ez alapján alakítunk vissza),
* a forrás azonosítóját és a mentés időpontját,
* a témaspecifikus szabály eredményét egy rögzített referencia-időpontra,
* SHA-256 ellenőrzőösszeget (sérült vagy csonka mentés felismerése).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Column, DateTime, Engine, Numeric, func, inspect, select, text

from backend.database import Base
from backend.models import Product, StockMovement
from backend.processing.rules import (
    MovementRecord,
    ProductSnapshot,
    ensure_utc,
    plan_reorders,
)

logger = logging.getLogger("maintenance.backup")

BACKUP_FORMAT = "raktar-backup-v1"
RULE_WINDOW_DAYS = 30
RULE_COVERAGE_DAYS = 14


class BackupError(Exception):
    """Hiányzó, sérült vagy érvénytelen mentés."""


class RestoreError(Exception):
    """A visszaállítás nem hajtható végre (pl. a cél nem üres)."""


class VerificationError(Exception):
    """A visszaállított adatbázis nem egyezik a mentéssel."""


# --- szerializálás (tiszta függvények) -------------------------------------------
def serialize_value(value: Any) -> Any:
    """Adatbázis-érték JSON-kompatibilis, egyértelmű alakra."""
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, Decimal):
        return format(value.quantize(Decimal("0.01")), "f")
    return value


def deserialize_value(column: Column, value: Any) -> Any:
    """JSON-érték visszaalakítása az oszlop típusa szerint."""
    if value is None:
        return None
    if isinstance(column.type, DateTime):
        return datetime.fromisoformat(value)
    if isinstance(column.type, Numeric):
        return Decimal(value)
    return value


def checksum(payload: dict) -> str:
    """Kanonikus JSON SHA-256 ellenőrzőösszege (a ``checksum`` mező nélkül)."""
    body = {k: v for k, v in payload.items() if k != "checksum"}
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def rule_result_from_tables(tables: dict, reference_time: datetime) -> list[dict]:
    """A szabály eredménye szerializált táblaadatokból."""
    products = [
        ProductSnapshot(r["id"], r["sku"], r["name"], r["stock"], r["min_stock"], r["lead_time_days"])
        for r in tables["products"]["rows"]
    ]
    movements = [
        MovementRecord(r["product_id"], r["kind"], r["quantity"], datetime.fromisoformat(r["occurred_at"]))
        for r in tables["stock_movements"]["rows"]
    ]
    result = plan_reorders(products, movements, reference_time, RULE_WINDOW_DAYS, RULE_COVERAGE_DAYS)
    return [s.__dict__.copy() for s in result]


# --- adatbázis-műveletek ---------------------------------------------------------------
def export_tables(engine: Engine) -> dict:
    """Az alkalmazás összes táblája szerializálva, konzisztens olvasással."""
    tables: dict[str, dict] = {}
    with engine.connect() as conn:
        if engine.dialect.name == "postgresql":
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            for table in Base.metadata.sorted_tables:
                pk = list(table.primary_key.columns)
                rows = conn.execute(select(table).order_by(*pk)).mappings().all()
                tables[table.name] = {
                    "columns": {c.name: str(c.type) for c in table.columns},
                    "rows": [{k: serialize_value(v) for k, v in row.items()} for row in rows],
                }
    return tables


def create_backup(engine: Engine, source_id: str, backup_dir: Path,
                  reference_time: datetime | None = None) -> Path:
    """Teljes mentés fájlba (atomikus írással). Visszaadja a fájl útvonalát."""
    created_at = datetime.now(timezone.utc).replace(microsecond=0)
    reference = ensure_utc(reference_time or created_at)
    tables = export_tables(engine)
    payload = {
        "format": BACKUP_FORMAT,
        "created_at": created_at.isoformat(),
        "source_id": source_id,
        "source_dialect": engine.dialect.name,
        "tables": tables,
        "rule_check": {
            "reference_time": reference.isoformat(),
            "window_days": RULE_WINDOW_DAYS,
            "coverage_days": RULE_COVERAGE_DAYS,
            "result": rule_result_from_tables(tables, reference),
        },
    }
    payload["checksum"] = checksum(payload)
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / f"backup_{source_id}_{created_at.strftime('%Y%m%dT%H%M%SZ')}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    counts = {name: len(t["rows"]) for name, t in tables.items()}
    logger.info("Mentés kész: %s (forrás: %s, sorok: %s)", path.name, source_id, counts)
    return path


def load_backup(path: Path | str | None) -> dict:
    """Mentés betöltése és ellenőrzése; hiányzó vagy hibás mentésnél :class:`BackupError`."""
    if not path:
        raise BackupError("Nincs megadva mentésfájl.")
    path = Path(path)
    if not path.is_file():
        raise BackupError(f"A mentésfájl nem található: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BackupError(f"A mentésfájl sérült (nem értelmezhető JSON): {path.name}") from exc
    if not isinstance(payload, dict) or payload.get("format") != BACKUP_FORMAT:
        raise BackupError("Ismeretlen mentésformátum.")
    if payload.get("checksum") != checksum(payload):
        raise BackupError("Az ellenőrzőösszeg nem egyezik: a mentés sérült vagy módosult.")
    expected = {t.name for t in Base.metadata.sorted_tables}
    if set(payload.get("tables", {})) != expected:
        raise BackupError(f"A mentésből táblák hiányoznak (várt: {sorted(expected)}).")
    return payload


def _app_row_count(engine: Engine) -> int:
    existing = set(inspect(engine).get_table_names())
    total = 0
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name in existing:
                total += conn.execute(select(func.count()).select_from(table)).scalar_one()
    return total


def _reset_sequences(conn, engine: Engine) -> None:
    """PostgreSQL-en a sorozatokat a legnagyobb azonosító utánra állítja."""
    if engine.dialect.name != "postgresql":
        return
    for table in Base.metadata.sorted_tables:
        conn.execute(text(
            f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
            f"(SELECT COALESCE(MAX(id), 0) + 1 FROM {table.name}), false)"
        ))


def restore_backup(backup: dict, engine: Engine) -> None:
    """Mentés visszaállítása alkalmazási adatoktól üres adatbázisba, egy tranzakcióban."""
    Base.metadata.create_all(engine)
    if _app_row_count(engine):
        raise RestoreError("A céladatbázis nem üres; a visszaállítás nem írja felül a meglévő adatot.")
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            rows = backup["tables"][table.name]["rows"]
            if rows:
                converted = [
                    {name: deserialize_value(table.c[name], value) for name, value in row.items()}
                    for row in rows
                ]
                conn.execute(table.insert(), converted)
        _reset_sequences(conn, engine)
    logger.info("Visszaállítás kész (%s).", engine.dialect.name)


def clear_app_tables(engine: Engine) -> None:
    """Az alkalmazás tábláinak eldobása – csak a futás által létrehozott célon használható."""
    Base.metadata.drop_all(engine)


@dataclass
class VerificationReport:
    """Az ellenőrzések eredménye."""

    checks: list[str] = field(default_factory=list)


def verify_restore(backup: dict, engine: Engine) -> VerificationReport:
    """Tartalom, kapcsolatok, szabályeredmény és azonosítóképzés ellenőrzése."""
    report = VerificationReport()
    restored = export_tables(engine)

    # 1. rekordok tartalma (nem csak a darabszám)
    for name, table in backup["tables"].items():
        if restored[name]["rows"] != table["rows"]:
            raise VerificationError(f"A(z) {name} tábla tartalma eltér a mentéstől.")
        if restored[name]["columns"] != table["columns"]:
            raise VerificationError(f"A(z) {name} tábla oszloptípusai eltérnek.")
        report.checks.append(f"{name}: {len(table['rows'])} sor tartalma egyezik")

    # 2. kapcsolatok: minden mozgás létező termékre mutat
    with engine.connect() as conn:
        orphans = conn.execute(
            select(func.count()).select_from(StockMovement.__table__)
            .outerjoin(Product.__table__, StockMovement.product_id == Product.id)
            .where(Product.id.is_(None))
        ).scalar_one()
    if orphans:
        raise VerificationError(f"{orphans} mozgás nem létező termékre hivatkozik.")
    report.checks.append("kapcsolatok: nincs árva mozgás")

    # 3. a szabály azonos referencia-időponttal azonos eredményt ad
    rule = backup["rule_check"]
    reference = datetime.fromisoformat(rule["reference_time"])
    if rule_result_from_tables(restored, reference) != rule["result"]:
        raise VerificationError("Az utánrendelési szabály eredménye eltér a mentéskorinál.")
    report.checks.append(f"szabály: {len(rule['result'])} javaslat egyezik ({rule['reference_time']})")

    # 4. azonosítóképzés: új rekord nem ütközik (próba, majd visszagörgetés)
    max_id = max((r["id"] for r in backup["tables"]["products"]["rows"]), default=0)
    with engine.connect() as conn:
        trans = conn.begin()
        try:
            new_id = conn.execute(
                Product.__table__.insert().returning(Product.id),
                {"sku": "__ID-PROBE__", "name": "probe", "category": "probe", "unit_price": Decimal("0"),
                 "stock": 0, "min_stock": 0, "lead_time_days": 0,
                 "created_at": datetime.now(timezone.utc)},
            ).scalar_one()
        finally:
            trans.rollback()
    if new_id <= max_id:
        raise VerificationError(f"Azonosítóütközés veszélye: új id={new_id}, legnagyobb={max_id}.")
    report.checks.append(f"azonosítóképzés: új id {new_id} > {max_id}")

    for line in report.checks:
        logger.info("Ellenőrzés OK – %s", line)
    return report
