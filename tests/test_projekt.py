from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from backend.adatbazis import Base, get_session
from backend.main import app
from backend.szabalyok import utanrendeles_szamol
from karbantarto.vezerlo import KarbantartasHiba, csere_szukseges, mentes_visszaallit_es_ellenoriz


@pytest.mark.parametrize(
    "keszlet,min_keszlet,napi_fogyas,szallitas,ar,elvart_allapot,elvart_db",
    [
        (30, 10, 2.0, 3, 1000.0, "KRITIKUS", 0),
        (10, 10, 2.0, 3, 1000.0, "KRITIKUS", 14),
        (10, 5, 2.0, 4, 1000.0, "RENDBEN", 0),
        (5, 5, 0.0, 3, 500.0, "KRITIKUS", 1),
        (8, 5, 0.0, 3, 500.0, "RENDBEN", 0),
    ],
)
def test_utanrendeles_szabaly(keszlet, min_keszlet, napi_fogyas, szallitas, ar, elvart_allapot, elvart_db):
    eredmeny = utanrendeles_szamol(keszlet, min_keszlet, napi_fogyas, szallitas, ar)
    assert eredmeny.allapot == elvart_allapot
    assert eredmeny.javasolt_mennyiseg == elvart_db
    assert eredmeny.becsult_koltseg == round(elvart_db * ar, 2)


@pytest.mark.parametrize(
    "keszlet,min_keszlet,napi_fogyas,szallitas,ar",
    [
        (-1, 5, 1.0, 3, 100.0),
        (5, -2, 1.0, 3, 100.0),
        (5, 2, -0.5, 3, 100.0),
        (5, 2, 1.0, 0, 100.0),
        (5, 2, 1.0, 3, 0.0),
    ],
)
def test_utanrendeles_hibas_bemenet(keszlet, min_keszlet, napi_fogyas, szallitas, ar):
    with pytest.raises(ValueError):
        utanrendeles_szamol(keszlet, min_keszlet, napi_fogyas, szallitas, ar)


def test_karbantartas_dontesek(tmp_path: Path):
    most = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    kell1, _ = csere_szukseges(
        {"id": "dpg-1", "status": "available", "expiresAt": (most + timedelta(days=1)).isoformat()},
        most,
        None,
        "dpg-1",
    )
    assert kell1 is False

    kell2, _ = csere_szukseges({"id": "dpg-2", "status": "creating"}, most, most - timedelta(minutes=5), None)
    assert kell2 is False

    kell3, _ = csere_szukseges(
        {"id": "dpg-3", "status": "available", "expiresAt": (most + timedelta(days=2)).isoformat()},
        most,
        None,
        None,
    )
    assert kell3 is True

    with pytest.raises(KarbantartasHiba):
        mentes_visszaallit_es_ellenoriz(tmp_path / "nincs.json", f"sqlite+pysqlite:///{tmp_path / 't1.db'}")

    rossz = tmp_path / "rossz.json"
    rossz.write_text(json.dumps({"kategoriak": "hibas"}), encoding="utf-8")
    with pytest.raises(KarbantartasHiba):
        mentes_visszaallit_es_ellenoriz(rossz, f"sqlite+pysqlite:///{tmp_path / 't2.db'}")


def test_api_integracio():
    test_engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(test_engine)

    def override_session():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as client:
            r_post = client.post(
                "/termekek",
                json={
                    "cikkszam": "TST-100",
                    "nev": "Teszt Router",
                    "kategoria": "Hálózat",
                    "keszlet": 2,
                    "min_keszlet": 5,
                    "napi_fogyas": 1.5,
                    "szallitasi_ido": 4,
                    "egysegar": 12000.0,
                },
            )
            assert r_post.status_code == 201
            adat = r_post.json()
            assert adat["cikkszam"] == "TST-100"
            assert adat["javaslat"]["allapot"] == "KRITIKUS"

            r_get = client.get(f"/termekek/{adat['id']}")
            assert r_get.status_code == 200
            assert r_get.json()["nev"] == "Teszt Router"
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()
