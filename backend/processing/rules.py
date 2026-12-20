"""Témaspecifikus szabály: utánrendelési javaslat (tiszta függvények).

A modul függvényei mellékhatásmentesek: nem érnek el fájlt, adatbázist vagy
hálózatot, nem módosítják a bemenetüket, és azonos bemenetre azonos eredményt adnak.

Szabály
-------
Bemenet: termékek (készlet, minimumkészlet, beszerzési idő napokban), a kiadási
mozgások, egy referencia-időpont (UTC), az átlagolási ablak és a fedezeti napok száma.

1. Átlagos napi fogyás = a ``(referencia - ablak, referencia]`` intervallumba eső
   ``out`` mozgások összege / ablak napjainak száma.
2. Utánrendelési pont = napi fogyás × beszerzési idő + minimumkészlet.
3. Ha készlet <= utánrendelési pont, javaslat készül:
   rendelendő = felfelé kerekítve(napi fogyás × (beszerzési idő + fedezeti napok)
   + minimumkészlet − készlet), legalább 1 darab.

Korlátok: a fogyás egyenletességét feltételezi, szezonalitást nem kezel; a már
megrendelt, úton lévő mennyiséget nem veszi figyelembe.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

EPSILON = 1e-9


@dataclass(frozen=True)
class ProductSnapshot:
    """A szabályhoz szükséges termékadatok (megváltoztathatatlan)."""

    product_id: int
    sku: str
    name: str
    stock: int
    min_stock: int
    lead_time_days: int


@dataclass(frozen=True)
class MovementRecord:
    """Egy készletmozgás a szabály szemszögéből."""

    product_id: int
    kind: str
    quantity: int
    occurred_at: datetime


@dataclass(frozen=True)
class ReorderSuggestion:
    """Utánrendelési javaslat egy termékre."""

    product_id: int
    sku: str
    name: str
    stock: int
    avg_daily_usage: float
    reorder_point: float
    suggested_quantity: int


def ensure_utc(moment: datetime) -> datetime:
    """Időzónás időpontot UTC-re vált; időzóna nélküli értéket UTC-nek tekint.

    Az SQLite időzóna nélkül adja vissza a tárolt UTC időket, ezért itt egységesítünk.
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _validate(product: ProductSnapshot, window_days: int, coverage_days: int) -> None:
    if window_days <= 0:
        raise ValueError("Az átlagolási ablaknak pozitívnak kell lennie.")
    if coverage_days < 0:
        raise ValueError("A fedezeti napok száma nem lehet negatív.")
    if product.stock < 0 or product.min_stock < 0 or product.lead_time_days < 0:
        raise ValueError(f"Érvénytelen termékadat: {product.sku}")


def average_daily_usage(
    movements: Iterable[MovementRecord],
    product_id: int,
    reference_time: datetime,
    window_days: int,
) -> float:
    """Átlagos napi kiadás a ``(referencia - ablak, referencia]`` intervallumban."""
    if window_days <= 0:
        raise ValueError("Az átlagolási ablaknak pozitívnak kell lennie.")
    ref = ensure_utc(reference_time)
    start = ref - timedelta(days=window_days)
    total = sum(
        m.quantity
        for m in movements
        if m.product_id == product_id
        and m.kind == "out"
        and start < ensure_utc(m.occurred_at) <= ref
    )
    return total / window_days


def compute_reorder_suggestion(
    product: ProductSnapshot,
    movements: Iterable[MovementRecord],
    reference_time: datetime,
    window_days: int = 30,
    coverage_days: int = 14,
) -> ReorderSuggestion | None:
    """Egy termék utánrendelési javaslata, vagy ``None``, ha nincs rá szükség."""
    _validate(product, window_days, coverage_days)
    usage = average_daily_usage(movements, product.product_id, reference_time, window_days)
    reorder_point = usage * product.lead_time_days + product.min_stock
    if product.stock >= reorder_point + EPSILON:
        return None
    target = usage * (product.lead_time_days + coverage_days) + product.min_stock
    quantity = max(1, math.ceil(target - product.stock - EPSILON))
    return ReorderSuggestion(
        product_id=product.product_id,
        sku=product.sku,
        name=product.name,
        stock=product.stock,
        avg_daily_usage=round(usage, 4),
        reorder_point=round(reorder_point, 4),
        suggested_quantity=quantity,
    )


def plan_reorders(
    products: Iterable[ProductSnapshot],
    movements: Iterable[MovementRecord],
    reference_time: datetime,
    window_days: int = 30,
    coverage_days: int = 14,
) -> tuple[ReorderSuggestion, ...]:
    """Az összes termék javaslata termékazonosító szerint rendezve."""
    movement_list = tuple(movements)
    suggestions = (
        compute_reorder_suggestion(p, movement_list, reference_time, window_days, coverage_days)
        for p in products
    )
    return tuple(sorted((s for s in suggestions if s), key=lambda s: s.product_id))


def summarize_by_category(
    rows: Iterable[tuple[str, int, float]],
) -> list[dict[str, float | int | str]]:
    """Kategóriánkénti összesítés ``(kategória, készlet, egységár)`` sorokból."""
    totals: dict[str, dict[str, float | int | str]] = {}
    for category, stock, unit_price in rows:
        entry = totals.setdefault(
            category, {"category": category, "product_count": 0, "total_stock": 0, "stock_value": 0.0}
        )
        entry["product_count"] = int(entry["product_count"]) + 1
        entry["total_stock"] = int(entry["total_stock"]) + stock
        entry["stock_value"] = round(float(entry["stock_value"]) + stock * unit_price, 2)
    return sorted(totals.values(), key=lambda e: str(e["category"]))
