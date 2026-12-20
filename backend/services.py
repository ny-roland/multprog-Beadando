"""Szolgáltatásréteg: az InventoryService vezérli a feldolgozást és a tranzakciókat."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from backend import repository
from backend.models import Product, StockMovement
from backend.processing.rules import (
    MovementRecord,
    ProductSnapshot,
    ReorderSuggestion,
    plan_reorders,
    summarize_by_category,
)
from backend.schemas import MovementCreate, ProductCreate

logger = logging.getLogger(__name__)


class NotFoundError(Exception):
    """A keresett erőforrás nem létezik."""


class ConflictError(Exception):
    """Az adat ütközik a meglévő állapottal (pl. foglalt cikkszám, kevés készlet)."""


class StorageError(Exception):
    """Sikertelen adatbázis-művelet."""


def to_snapshot(product: Product) -> ProductSnapshot:
    """ORM-termékből a szabály bemenete."""
    return ProductSnapshot(
        product_id=product.id,
        sku=product.sku,
        name=product.name,
        stock=product.stock,
        min_stock=product.min_stock,
        lead_time_days=product.lead_time_days,
    )


def to_movement_record(movement: StockMovement) -> MovementRecord:
    """ORM-mozgásból a szabály bemenete."""
    return MovementRecord(
        product_id=movement.product_id,
        kind=movement.kind,
        quantity=movement.quantity,
        occurred_at=movement.occurred_at,
    )


class InventoryService:
    """Raktárműveletek egy adatbázis-munkameneten belül.

    Az osztály felel a tranzakciók véglegesítéséért és hiba esetén a
    visszagörgetésért; a számítást a tiszta szabályfüggvényekre bízza.
    """

    def __init__(self, session: Session) -> None:
        self.session = session

    # --- olvasás -----------------------------------------------------------
    def list_products(self, category: str | None = None, low_stock_only: bool = False) -> list[Product]:
        """Termékek listája; ``low_stock_only`` esetén csak a minimum alattiak/egyenlőek."""
        products = repository.list_products(self.session, category)
        if low_stock_only:
            products = [p for p in products if p.stock <= p.min_stock]
        return products

    def get_product(self, product_id: int) -> Product:
        """Termék lekérése, vagy :class:`NotFoundError`."""
        product = repository.get_product(self.session, product_id)
        if product is None:
            raise NotFoundError(f"Nincs {product_id} azonosítójú termék.")
        return product

    def recent_movements(self, product_id: int) -> list[StockMovement]:
        """Egy termék legutóbbi mozgásai."""
        return repository.recent_movements(self.session, product_id)

    def reorder_suggestions(
        self, reference_time: datetime | None = None, window_days: int = 30, coverage_days: int = 14
    ) -> tuple[datetime, tuple[ReorderSuggestion, ...]]:
        """A szabály futtatása az adatbázis aktuális adatain."""
        ref = reference_time or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        products = [to_snapshot(p) for p in repository.list_products(self.session)]
        movements = [to_movement_record(m) for m in repository.all_movements(self.session)]
        return ref, plan_reorders(products, movements, ref, window_days, coverage_days)

    def category_stats(self) -> list[dict]:
        """Kategóriánkénti összesítés."""
        rows = [(p.category, p.stock, float(p.unit_price)) for p in repository.list_products(self.session)]
        return summarize_by_category(rows)

    # --- írás ----------------------------------------------------------------
    def create_product(self, data: ProductCreate) -> Product:
        """Új termék mentése; foglalt cikkszámnál :class:`ConflictError`."""
        if repository.get_product_by_sku(self.session, data.sku):
            raise ConflictError(f"A(z) {data.sku} cikkszám már létezik.")
        product = Product(**data.model_dump())
        self.session.add(product)
        self._commit(f"termék létrehozva: {data.sku}")
        return product

    def record_movement(self, product_id: int, data: MovementCreate) -> StockMovement:
        """Készletmozgás rögzítése és a készlet frissítése egy tranzakcióban."""
        product = self.get_product(product_id)
        if data.kind == "out" and data.quantity > product.stock:
            raise ConflictError(
                f"Nincs elég készlet: {product.stock} db van, {data.quantity} db kiadását kérték."
            )
        product.stock += data.quantity if data.kind == "in" else -data.quantity
        movement = StockMovement(
            product_id=product.id,
            kind=data.kind,
            quantity=data.quantity,
            occurred_at=data.occurred_at or datetime.now(timezone.utc),
            note=data.note,
        )
        self.session.add(movement)
        self._commit(f"mozgás rögzítve: termék={product.id} {data.kind} {data.quantity}")
        return movement

    def _commit(self, message: str) -> None:
        try:
            self.session.commit()
            logger.info(message)
        except IntegrityError as exc:
            self.session.rollback()
            logger.warning("Integritási hiba, visszagörgetve: %s", exc.orig)
            raise ConflictError("Az adat ütközik egy meglévő rekorddal.") from exc
        except SQLAlchemyError as exc:
            self.session.rollback()
            logger.error("Adatbázis-hiba, visszagörgetve: %s", exc)
            raise StorageError("Az adatbázis-művelet nem sikerült.") from exc
