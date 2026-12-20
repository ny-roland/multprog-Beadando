"""Egységtesztek a témaspecifikus utánrendelési szabályra.

Kézi levezetés a ``base`` termékre (min=5, beszerzés=7 nap, ablak=30, fedezet=14):
* az ablakban 60 db kiadás → napi fogyás 60/30 = 2,0
* utánrendelési pont = 2,0 × 7 + 5 = 19
* cél = 2,0 × (7 + 14) + 5 = 47  →  rendelendő = 47 − készlet
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.processing.rules import (
    MovementRecord,
    ProductSnapshot,
    average_daily_usage,
    compute_reorder_suggestion,
    plan_reorders,
    summarize_by_category,
)

REF = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def product(stock: int, min_stock: int = 5, lead: int = 7) -> ProductSnapshot:
    return ProductSnapshot(1, "SKU-1", "Teszttermék", stock, min_stock, lead)


# 60 db kiadás az ablakon belül, plusz zajok, amelyeket a szabálynak ki kell hagynia
MOVES = (
    MovementRecord(1, "out", 20, REF - timedelta(days=1)),
    MovementRecord(1, "out", 25, REF - timedelta(days=10)),
    MovementRecord(1, "out", 15, REF),                                # pontosan a referencián: benne van
    MovementRecord(1, "out", 99, REF - timedelta(days=30)),           # az ablak nyitott alsó határa: kimarad
    MovementRecord(1, "out", 50, REF + timedelta(minutes=1)),         # jövőbeli: kimarad
    MovementRecord(1, "in", 500, REF - timedelta(days=2)),            # beérkezés: nem fogyás
    MovementRecord(2, "out", 70, REF - timedelta(days=3)),            # másik termék: kimarad
)


@pytest.mark.parametrize(
    ("case", "stock", "expected_qty"),
    [
        ("normál: jóval a pont alatt", 10, 37),          # 47 - 10
        ("határeset: pont az utánrendelési ponton", 19, 28),  # 47 - 19
        ("határeset: eggyel a pont felett", 20, None),
        ("nulla készlet", 0, 47),
    ],
)
def test_reorder_rule_cases(case: str, stock: int, expected_qty: int | None) -> None:
    result = compute_reorder_suggestion(product(stock), MOVES, REF, window_days=30, coverage_days=14)
    if expected_qty is None:
        assert result is None, case
    else:
        assert result is not None, case
        assert result.avg_daily_usage == 2.0
        assert result.reorder_point == 19.0
        assert result.suggested_quantity == expected_qty, case


@pytest.mark.parametrize(
    ("snapshot", "window", "coverage"),
    [
        (product(10), 0, 14),                 # nem pozitív ablak
        (product(10), 30, -1),                # negatív fedezet
        (product(-1), 30, 14),                # negatív készlet
        (product(10, lead=-3), 30, 14),       # negatív beszerzési idő
    ],
)
def test_reorder_rule_rejects_invalid_input(snapshot: ProductSnapshot, window: int, coverage: int) -> None:
    with pytest.raises(ValueError):
        compute_reorder_suggestion(snapshot, MOVES, REF, window, coverage)


def test_rule_is_pure_and_handles_no_history() -> None:
    moves = list(MOVES)
    snapshot_before = list(moves)
    # forgalom nélkül a fogyás 0 → a pont a minimumkészlet; 5 db-nál javaslat legalább 1 db
    no_usage = compute_reorder_suggestion(product(5), [], REF)
    assert no_usage is not None and no_usage.suggested_quantity == 1
    assert average_daily_usage(moves, 1, REF, 30) == 2.0
    assert moves == snapshot_before  # a bemenet nem változott
    first = plan_reorders([product(10)], moves, REF)
    assert first == plan_reorders([product(10)], moves, REF)  # determinisztikus


def test_summarize_by_category() -> None:
    rows = [("Festék", 2, 1000.0), ("Kötőelem", 10, 50.5), ("Festék", 1, 500.0)]
    assert summarize_by_category(rows) == [
        {"category": "Festék", "product_count": 2, "total_stock": 3, "stock_value": 2500.0},
        {"category": "Kötőelem", "product_count": 1, "total_stock": 10, "stock_value": 505.0},
    ]
