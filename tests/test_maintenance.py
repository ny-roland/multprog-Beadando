"""Egységtesztek a karbantartási döntésekre – helyettesített szolgáltatói válaszokkal.

Egyik teszt sem hív valódi felhős API-t: a Render-kliens ``httpx.MockTransport``-ot kap.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import Engine

from maintenance import backup as bk
from maintenance.config import MaintenanceConfig
from maintenance.decisions import Action, DbStatus, decide
from maintenance.render_client import (
    PermanentProviderError,
    RenderClient,
    TransientProviderError,
    with_retries,
)
from maintenance.state import StateStore
from maintenance.swap import SwapController, UncertainStateError
from scripts.init_db import seed

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


async def _no_sleep(_: float) -> None:
    return None


def mock_client(handler) -> RenderClient:
    return RenderClient("test-key", "https://api.test/v1", transport=httpx.MockTransport(handler))


# --- 1. átmeneti szolgáltatói hiba ---------------------------------------------------------
@pytest.mark.parametrize(
    ("responses", "expected", "calls"),
    [
        ([503, 503, 200], "ok", 3),          # átmeneti hiba után siker
        ([429, 200], "ok", 2),               # híváskorlát után siker
        ([503] * 4, TransientProviderError, 4),  # korlátozott számú próbálkozás, utána hiba
        ([403], PermanentProviderError, 1),  # jogosultsági hiba: nincs ismétlés
        ([402], PermanentProviderError, 1),  # kvóta/fizetés: nincs ismétlés, nincs csomagváltás
    ],
)
def test_transient_provider_errors_are_retried_limited(responses, expected, calls) -> None:
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        code = responses[len(seen)]
        seen.append(code)
        if code == 200:
            return httpx.Response(200, json={"id": "dpg-1", "status": "available"})
        return httpx.Response(code, json={"message": "error"})

    async def scenario():
        async with mock_client(handler) as client:
            return await with_retries(lambda: client.get_postgres("dpg-1"), attempts=4, sleep=_no_sleep)

    if expected == "ok":
        assert asyncio.run(scenario())["status"] == "available"
    else:
        with pytest.raises(expected):
            asyncio.run(scenario())
    assert len(seen) == calls


# --- 2. hiányzó vagy hibás mentés -----------------------------------------------------------
@pytest.mark.parametrize("defect", ["missing", "not_json", "tampered", "wrong_format", "valid"])
def test_backup_validation(defect: str, engine: Engine, tmp_path: Path) -> None:
    seed(engine)
    path = bk.create_backup(engine, "dpg-src", tmp_path / "backups",
                            reference_time=datetime(2026, 12, 15, tzinfo=timezone.utc))
    if defect == "missing":
        path = tmp_path / "nincs.json"
    elif defect == "not_json":
        path.write_text("{csonka", encoding="utf-8")
    elif defect == "tampered":
        data = json.loads(path.read_text(encoding="utf-8"))
        data["tables"]["products"]["rows"][0]["stock"] += 1   # ellenőrzőösszeg nem frissül
        path.write_text(json.dumps(data), encoding="utf-8")
    elif defect == "wrong_format":
        data = json.loads(path.read_text(encoding="utf-8"))
        data["format"] = "mas-formatum"
        data["checksum"] = bk.checksum(data)
        path.write_text(json.dumps(data), encoding="utf-8")

    if defect == "valid":
        assert bk.load_backup(path)["source_id"] == "dpg-src"
    else:
        with pytest.raises(bk.BackupError):
            bk.load_backup(path)


# --- 3. félbeszakadt létrehozás utáni újrafuttatás -------------------------------------
@pytest.mark.parametrize(
    ("listed", "expect_create", "expect_error"),
    [
        (["raktar-db-RUN1"], False, False),               # már létrejött: átvesszük, nem hozunk létre
        ([], True, False),                                # biztosan nem jött létre: egyszer létrehozzuk
        (["raktar-db-RUN1", "raktar-db-RUN1"], False, True),  # kétértelmű: leáll, nem találgat
    ],
)
def test_resume_after_interrupted_create(listed, expect_create, expect_error, tmp_path: Path) -> None:
    posts: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/postgres"):
            return httpx.Response(200, json=[{"cursor": str(i), "postgres": {"id": f"dpg-new-{i}", "name": n}}
                                             for i, n in enumerate(listed)])
        if request.method == "POST" and request.url.path.endswith("/postgres"):
            posts.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "dpg-created", "name": "raktar-db-RUN1"})
        return httpx.Response(500)

    store = StateStore(tmp_path / "state.json")
    store.save({
        "active_postgres_id": "dpg-old", "completed_requests": [], "runs": [], "last_check": None,
        "current_run": {
            "run_id": "RUN1", "status": "failed", "reason": "teszt", "request_id": "req-1",
            "source_postgres_id": "dpg-old", "new_postgres_name": "raktar-db-RUN1",
            "new_postgres_id": None, "create_requested": True,      # időtúllépés után szakadt meg
            "backup_path": None, "error": "create_new: timeout",
            "steps": {s: "2026-12-20T10:00:00+00:00" for s in
                      ("preflight", "maintenance_on", "final_backup", "local_verify", "delete_old")},
        },
    })
    cfg = MaintenanceConfig(render_owner_id="own-1", new_db_plan="free", new_db_region="frankfurt",
                            new_db_version="16", state_dir=tmp_path)

    async def scenario() -> None:
        async with mock_client(handler) as client:
            controller = SwapController(cfg, client, store, backend_http=httpx.AsyncClient(), sleep=_no_sleep)
            await controller.step_create_new()

    if expect_error:
        with pytest.raises(UncertainStateError):
            asyncio.run(scenario())
        assert store.load()["current_run"]["new_postgres_id"] is None
    else:
        asyncio.run(scenario())
        run = store.load()["current_run"]
        assert run["new_postgres_id"] == ("dpg-created" if expect_create else "dpg-new-0")
        assert "create_new" in run["steps"]
    assert len(posts) == (1 if expect_create else 0)
    if posts:
        assert posts[0]["plan"] == "free" and posts[0]["region"] == "frankfurt" and posts[0]["version"] == "16"


# --- 4. csere-döntés -----------------------------------------------------------------------
AVAILABLE = DbStatus("dpg-1", "available", NOW + timedelta(days=20))


@pytest.mark.parametrize(
    ("status", "planned", "completed", "expected"),
    [
        (AVAILABLE, None, set(), Action.NONE),                                   # minden rendben
        (DbStatus("dpg-1", "available", NOW + timedelta(days=3)), None, set(), Action.SWAP),  # lejárat közel
        (AVAILABLE, NOW - timedelta(minutes=1), set(), Action.SWAP),             # esedékes karbantartás
        (AVAILABLE, NOW + timedelta(hours=1), set(), Action.NONE),               # még nem esedékes
        (AVAILABLE, NOW - timedelta(minutes=1), {"req-1"}, Action.ALREADY_DONE),  # már teljesült
        (None, NOW - timedelta(minutes=1), set(), Action.NONE),                  # kapcsolódási hiba: nincs csere
        # 12:30 budapesti idő (+01:00) = 11:30 UTC, ami már esedékes; időzóna nélkül
        # összehasonlítva tévesen "még nem esedékes" lenne
        (AVAILABLE, datetime(2026, 12, 20, 12, 30, tzinfo=timezone(timedelta(hours=1))), set(),
         Action.SWAP),
    ],
)
def test_swap_decision(status, planned, completed, expected) -> None:
    decision = decide(status, NOW, planned, "req-1", completed, timedelta(days=5))
    assert decision.action is expected, decision.reason


def test_decision_rejects_naive_time() -> None:
    with pytest.raises(ValueError):
        decide(AVAILABLE, datetime(2026, 12, 20, 12, 0), None, "", set(), timedelta(days=5))
