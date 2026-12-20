"""Mentés → visszaállítás → ellenőrzés teljes köre helyi adatbázisokkal."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from backend.models import Product, StockMovement
from maintenance import backup as bk
from scripts.init_db import seed

REF = datetime(2026, 12, 15, tzinfo=timezone.utc)


def test_backup_restore_roundtrip_keeps_changes_and_ids(engine: Engine, second_engine: Engine,
                                                         tmp_path: Path) -> None:
    seed(engine)
    # a kezdeti betöltés utáni módosítás és új rekord is kerüljön a mentésbe
    with Session(engine) as session:
        first = session.scalar(select(Product).order_by(Product.id))
        first.stock = 3
        first_id = first.id
        session.add(Product(sku="NEW-1", name="Új termék", category="Teszt",
                            unit_price=Decimal("12.50"), stock=1, min_stock=2, lead_time_days=3))
        session.commit()

    path = bk.create_backup(engine, "dpg-src", tmp_path, reference_time=REF)
    backup = bk.load_backup(path)
    assert backup["source_id"] == "dpg-src" and backup["created_at"]
    assert any(r["sku"] == "NEW-1" for r in backup["tables"]["products"]["rows"])

    bk.restore_backup(backup, second_engine)
    report = bk.verify_restore(backup, second_engine)
    assert len(report.checks) == 5

    # új rekord a visszaállított adatbázisban nem ütközik
    with Session(second_engine) as session:
        max_id = max(r["id"] for r in backup["tables"]["products"]["rows"])
        product = Product(sku="AFTER-1", name="x", category="x", unit_price=Decimal("1"),
                          stock=0, min_stock=0, lead_time_days=0)
        session.add(product)
        session.commit()
        assert product.id > max_id
        assert session.get(Product, first_id).stock == 3

    # nem üres célba nem állít vissza (nincs duplikálás)
    with pytest.raises(bk.RestoreError):
        bk.restore_backup(backup, second_engine)


def test_verify_detects_changed_content(engine: Engine, second_engine: Engine, tmp_path: Path) -> None:
    seed(engine)
    backup = bk.load_backup(bk.create_backup(engine, "dpg-src", tmp_path, reference_time=REF))
    bk.restore_backup(backup, second_engine)
    with Session(second_engine) as session:
        session.delete(session.scalar(select(StockMovement).order_by(StockMovement.id)))
        session.commit()
    with pytest.raises(bk.VerificationError):
        bk.verify_restore(backup, second_engine)
