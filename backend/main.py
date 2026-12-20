"""FastAPI-alkalmazás: végpontok, hibakezelés és karbantartási írászár."""
from __future__ import annotations

import hmac
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.database import get_db, get_engine, init_db
from backend.logging_config import setup_logging
from backend.schemas import (
    CategoryStat,
    ErrorOut,
    MaintenanceStatus,
    MovementCreate,
    MovementOut,
    ProductCreate,
    ProductDetail,
    ProductOut,
    ReorderReport,
    ReorderSuggestionOut,
)
from backend.services import ConflictError, InventoryService, NotFoundError, StorageError

logger = logging.getLogger("backend")
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class WriteTracker:
    """Számolja a folyamatban lévő írásokat (a karbantartó ezt várja meg)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0

    def __enter__(self) -> WriteTracker:
        with self._lock:
            self._active += 1
        return self

    def __exit__(self, *exc: object) -> None:
        with self._lock:
            self._active -= 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging(settings.log_level)
    app.state.maintenance = settings.maintenance_mode
    app.state.writes = WriteTracker()
    if settings.create_tables_on_startup:
        init_db()
    logger.info("Backend elindult (karbantartási mód: %s)", app.state.maintenance)
    yield
    logger.info("Backend leáll")


app = FastAPI(
    title="Raktárkészlet API",
    description="Készletnyilvántartás és utánrendelési javaslat.",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def maintenance_write_guard(request: Request, call_next):
    """Karbantartás alatt minden alkalmazási írást 503-mal elutasít.

    A zár a szerveroldalon érvényes, így a felület megkerülésével sem lehet írni.
    """
    is_write = request.method in WRITE_METHODS and not request.url.path.startswith("/admin")
    if is_write and getattr(request.app.state, "maintenance", False):
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Karbantartás miatt az írás átmenetileg szünetel."},
            headers={"Retry-After": "300"},
        )
    if is_write:
        with request.app.state.writes:
            return await call_next(request)
    return await call_next(request)


def get_service(db: Annotated[Session, Depends(get_db)]) -> InventoryService:
    """Szolgáltatás példányosítása kérésenként."""
    return InventoryService(db)


ServiceDep = Annotated[InventoryService, Depends(get_service)]
ERRORS = {404: {"model": ErrorOut}, 409: {"model": ErrorOut}, 503: {"model": ErrorOut}}


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if isinstance(exc, StorageError):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    raise exc


# --- infrastruktúra (nem számít alkalmazási végpontnak) ------------------------
@app.get("/health", tags=["infra"])
def health() -> dict[str, str]:
    """Egyszerű életjel."""
    return {"status": "ok"}


@app.get("/admin/maintenance", response_model=MaintenanceStatus, tags=["infra"])
def maintenance_status(
    request: Request, x_admin_token: Annotated[str | None, Header()] = None
) -> MaintenanceStatus:
    """Karbantartási állapot és folyamatban lévő írások száma (csak tokennel)."""
    expected = get_settings().admin_token
    if not expected or not x_admin_token or not hmac.compare_digest(expected, x_admin_token):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Érvénytelen admin token.")
    return MaintenanceStatus(
        maintenance=request.app.state.maintenance,
        active_writes=request.app.state.writes.active,
        database_dialect=get_engine().dialect.name,
    )


# --- alkalmazási végpontok -----------------------------------------------------
@app.get("/products", response_model=list[ProductOut], tags=["products"])
def list_products(
    service: ServiceDep,
    category: str | None = None,
    low_stock: bool = False,
) -> list[ProductOut]:
    """Termékek listázása kategória és alacsony készlet szerinti szűréssel."""
    return [ProductOut.model_validate(p) for p in service.list_products(category, low_stock)]


@app.post("/products", response_model=ProductOut, status_code=201, responses=ERRORS, tags=["products"])
def create_product(data: ProductCreate, service: ServiceDep) -> ProductOut:
    """Új termék felvétele."""
    try:
        return ProductOut.model_validate(service.create_product(data))
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
        raise


@app.get("/products/{product_id}", response_model=ProductDetail, responses=ERRORS, tags=["products"])
def get_product(product_id: int, service: ServiceDep) -> ProductDetail:
    """Termék részletei a legutóbbi mozgásokkal."""
    try:
        product = service.get_product(product_id)
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
        raise
    movements = [MovementOut.model_validate(m) for m in service.recent_movements(product_id)]
    return ProductDetail(**ProductOut.model_validate(product).model_dump(), recent_movements=movements)


@app.post(
    "/products/{product_id}/movements",
    response_model=MovementOut,
    status_code=201,
    responses=ERRORS,
    tags=["products"],
)
def create_movement(product_id: int, data: MovementCreate, service: ServiceDep) -> MovementOut:
    """Beérkezés vagy kiadás rögzítése; a készlet ugyanabban a tranzakcióban változik."""
    try:
        return MovementOut.model_validate(service.record_movement(product_id, data))
    except Exception as exc:  # noqa: BLE001
        _raise_http(exc)
        raise


@app.get("/reorder-suggestions", response_model=ReorderReport, tags=["analysis"])
def reorder_suggestions(
    service: ServiceDep,
    reference_time: datetime | None = None,
    window_days: Annotated[int, Query(ge=1, le=365)] = 30,
    coverage_days: Annotated[int, Query(ge=0, le=365)] = 14,
) -> ReorderReport:
    """Utánrendelési javaslatok a témaspecifikus szabály alapján."""
    ref, suggestions = service.reorder_suggestions(reference_time, window_days, coverage_days)
    return ReorderReport(
        reference_time=ref,
        window_days=window_days,
        coverage_days=coverage_days,
        suggestions=[ReorderSuggestionOut(**s.__dict__) for s in suggestions],
    )


@app.get("/stats/categories", response_model=list[CategoryStat], tags=["analysis"])
def category_stats(service: ServiceDep) -> list[CategoryStat]:
    """Kategóriánkénti készlet és készletérték."""
    return [CategoryStat(**row) for row in service.category_stats()]
