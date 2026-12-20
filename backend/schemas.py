"""Pydantic-modellek az API kérés- és választörzseihez."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ProductCreate(BaseModel):
    """Új termék felvétele."""

    sku: str = Field(min_length=2, max_length=40, pattern=r"^[A-Za-z0-9\-_]+$")
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=60)
    unit_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    stock: int = Field(ge=0, default=0)
    min_stock: int = Field(ge=0, default=0)
    lead_time_days: int = Field(ge=0, le=365, default=7)


class ProductOut(BaseModel):
    """Termék válaszban."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sku: str
    name: str
    category: str
    unit_price: Decimal
    stock: int
    min_stock: int
    lead_time_days: int


class MovementCreate(BaseModel):
    """Készletmozgás rögzítése."""

    kind: Literal["in", "out"]
    quantity: int = Field(gt=0, le=1_000_000)
    occurred_at: datetime | None = None
    note: str | None = Field(default=None, max_length=200)


class MovementOut(BaseModel):
    """Készletmozgás válaszban."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    kind: str
    quantity: int
    occurred_at: datetime
    note: str | None


class ProductDetail(ProductOut):
    """Termék a legutóbbi mozgásaival."""

    recent_movements: list[MovementOut]


class ReorderSuggestionOut(BaseModel):
    """Utánrendelési javaslat."""

    product_id: int
    sku: str
    name: str
    stock: int
    avg_daily_usage: float
    reorder_point: float
    suggested_quantity: int


class ReorderReport(BaseModel):
    """A szabály futtatásának eredménye a használt paraméterekkel."""

    reference_time: datetime
    window_days: int
    coverage_days: int
    suggestions: list[ReorderSuggestionOut]


class CategoryStat(BaseModel):
    """Kategóriánkénti készletösszesítés."""

    category: str
    product_count: int
    total_stock: int
    stock_value: float


class MaintenanceStatus(BaseModel):
    """Karbantartási állapot (csak admin tokennel olvasható)."""

    maintenance: bool
    active_writes: int
    database_dialect: str


class ErrorOut(BaseModel):
    """Hibaválasz."""

    detail: str
