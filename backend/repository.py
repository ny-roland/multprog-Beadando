"""Adatelérési réteg: SQLAlchemy-lekérdezések (üzleti logika nélkül)."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models import Product, StockMovement


def list_products(session: Session, category: str | None = None) -> list[Product]:
    """Termékek listája, opcionálisan kategóriára szűrve."""
    stmt = select(Product).order_by(Product.id)
    if category:
        stmt = stmt.where(func.lower(Product.category) == category.lower())
    return list(session.scalars(stmt))


def get_product(session: Session, product_id: int) -> Product | None:
    """Termék azonosító alapján."""
    return session.get(Product, product_id)


def get_product_by_sku(session: Session, sku: str) -> Product | None:
    """Termék cikkszám alapján."""
    return session.scalar(select(Product).where(Product.sku == sku))


def recent_movements(session: Session, product_id: int, limit: int = 20) -> list[StockMovement]:
    """Egy termék legutóbbi mozgásai."""
    stmt = (
        select(StockMovement)
        .where(StockMovement.product_id == product_id)
        .order_by(StockMovement.occurred_at.desc(), StockMovement.id.desc())
        .limit(limit)
    )
    return list(session.scalars(stmt))


def all_movements(session: Session) -> list[StockMovement]:
    """Az összes mozgás (a szabály bemenete)."""
    return list(session.scalars(select(StockMovement).order_by(StockMovement.id)))
