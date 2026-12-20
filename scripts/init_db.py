"""Adatbázis-inicializálás: táblák létrehozása és kezdőadatok betöltése CSV-ből.

Használat (a projekt gyökeréből)::

    python -m scripts.init_db            # a DATABASE_URL adatbázisba
    python -m scripts.init_db --url sqlite:///./demo.db

Ismételt futtatás nem duplikál: ha már vannak termékek, a betöltés kimarad.
A CSV-ben szereplő készlet a jelenlegi állapot; a mozgások múltbeli forgalom,
ezért betöltéskor nem módosítják a készletet.
"""
from __future__ import annotations

import argparse
import csv
import logging
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.database import init_db, make_engine
from backend.logging_config import setup_logging
from backend.models import Product, StockMovement

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
logger = logging.getLogger("init_db")


def seed(engine: Engine, data_dir: Path = DATA_DIR) -> int:
    """Kezdőadatok betöltése üres adatbázisba; visszaadja a betöltött termékek számát."""
    init_db(engine)
    with Session(engine) as session:
        if session.scalar(select(func.count(Product.id))):
            logger.info("Már vannak termékek, a betöltés kimarad.")
            return 0
        by_sku: dict[str, Product] = {}
        with open(data_dir / "seed_products.csv", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                product = Product(
                    sku=row["sku"],
                    name=row["name"],
                    category=row["category"],
                    unit_price=Decimal(row["unit_price"]),
                    stock=int(row["stock"]),
                    min_stock=int(row["min_stock"]),
                    lead_time_days=int(row["lead_time_days"]),
                )
                session.add(product)
                by_sku[product.sku] = product
        session.flush()
        with open(data_dir / "seed_movements.csv", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                session.add(
                    StockMovement(
                        product_id=by_sku[row["sku"]].id,
                        kind=row["kind"],
                        quantity=int(row["quantity"]),
                        occurred_at=datetime.fromisoformat(row["occurred_at"]),
                        note="kezdőadat",
                    )
                )
        session.commit()
        logger.info("%d termék betöltve.", len(by_sku))
        return len(by_sku)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", help="Adatbázis címe (alapértelmezés: DATABASE_URL)")
    args = parser.parse_args()
    setup_logging()
    seed(make_engine(args.url or get_settings().sqlalchemy_url))


if __name__ == "__main__":
    main()
