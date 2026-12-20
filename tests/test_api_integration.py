"""API-integrációs teszt: HTTP-kérés → szolgáltatás → tesztadatbázis → HTTP-válasz."""
from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from backend.database import get_db
from backend.main import app
from backend.models import Product, StockMovement


@pytest.fixture
def client(engine: Engine) -> Iterator[TestClient]:
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_product_and_movement_flow(client: TestClient, engine: Engine) -> None:
    # létrehozás
    payload = {"sku": "TST-1", "name": "Tesztcsavar", "category": "Kötőelemek",
               "unit_price": "100.00", "stock": 10, "min_stock": 5, "lead_time_days": 7}
    created = client.post("/products", json=payload)
    assert created.status_code == 201
    product_id = created.json()["id"]

    # adatbázis-állapot
    with Session(engine) as session:
        stored = session.scalar(select(Product).where(Product.sku == "TST-1"))
        assert stored is not None and stored.stock == 10

    # kiadás: a készlet ugyanabban a tranzakcióban csökken
    moved = client.post(f"/products/{product_id}/movements",
                        json={"kind": "out", "quantity": 6, "occurred_at": "2026-12-14T10:00:00Z"})
    assert moved.status_code == 201
    with Session(engine) as session:
        assert session.get(Product, product_id).stock == 4
        assert session.scalar(select(StockMovement.quantity).where(StockMovement.product_id == product_id)) == 6

    # visszaolvasás az API-n át
    detail = client.get(f"/products/{product_id}")
    assert detail.status_code == 200
    assert detail.json()["stock"] == 4 and len(detail.json()["recent_movements"]) == 1

    # szabály: 6 db / 30 nap = 0,2/nap; pont = 0,2*7+5 = 6,4 ≥ 4 → javaslat
    # cél = 0,2*(7+14)+5 = 9,2 → ceil(9,2-4) = 6
    report = client.get("/reorder-suggestions", params={"reference_time": "2026-12-15T00:00:00Z"})
    assert report.status_code == 200
    assert report.json()["suggestions"][0]["suggested_quantity"] == 6

    # hibás esetek
    assert client.post("/products", json=payload).status_code == 409           # foglalt cikkszám
    assert client.get("/products/9999").status_code == 404                     # nem létezik
    too_much = client.post(f"/products/{product_id}/movements", json={"kind": "out", "quantity": 99})
    assert too_much.status_code == 409                                         # kevés készlet
    with Session(engine) as session:
        assert session.get(Product, product_id).stock == 4                    # nem változott
    assert client.post("/products", json={**payload, "sku": "x"}).status_code == 422  # validáció


def test_write_blocked_in_maintenance(client: TestClient) -> None:
    app.state.maintenance = True
    try:
        response = client.post("/products", json={"sku": "M-1", "name": "x", "category": "x",
                                                   "unit_price": "1"})
        assert response.status_code == 503
        assert client.get("/products").status_code == 200   # olvasás működik
        status = client.get("/admin/maintenance", headers={"X-Admin-Token": "test-admin-token"})
        assert status.json()["maintenance"] is True
        assert client.get("/admin/maintenance").status_code == 401
    finally:
        app.state.maintenance = False
