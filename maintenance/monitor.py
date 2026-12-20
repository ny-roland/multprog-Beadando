"""Időzített, aszinkron állapotellenőrzés (APScheduler + httpx.AsyncClient)."""
from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from maintenance.config import MaintenanceConfig
from maintenance.decisions import Action, Decision, decide, to_db_status
from maintenance.render_client import ProviderError, RenderClient, with_retries
from maintenance.state import FileLock, LockError, StateStore, now_iso
from maintenance.swap import SwapController

logger = logging.getLogger("maintenance.monitor")


def state_store(cfg: MaintenanceConfig) -> StateStore:
    return StateStore(cfg.state_dir / "controller_state.json")


async def check_once(cfg: MaintenanceConfig, client: RenderClient, store: StateStore,
                     allow_swap: bool = False) -> Decision:
    """Egy ellenőrzés: állapot lekérése, döntés, naplózás, engedély esetén csere."""
    state = store.load()
    active_id = state.get("active_postgres_id") or cfg.render_postgres_id
    status = None
    try:
        payload = await with_retries(lambda: client.get_postgres(active_id), cfg.max_retries,
                                     cfg.retry_base_delay_seconds, description="állapotlekérdezés")
        status = to_db_status(payload)
        logger.info("Állapot: példány=%s státusz=%s lejárat=%s", status.postgres_id, status.status,
                    status.expires_at.isoformat() if status.expires_at else "nincs megadva")
    except ProviderError as exc:
        logger.error("Állapotlekérdezés sikertelen: %s", exc)

    decision = decide(
        status,
        now=datetime.now(timezone.utc),
        planned_maintenance_at=cfg.planned_maintenance_at,
        request_id=cfg.maintenance_request_id,
        completed_requests=frozenset(state.get("completed_requests", [])),
        expiry_threshold=timedelta(days=cfg.expiry_threshold_days),
    )
    logger.info("Döntés: %s – %s", decision.action.value, decision.reason)
    state["last_check"] = {"at": now_iso(), "postgres_id": active_id,
                           "status": status.status if status else None,
                           "action": decision.action.value, "reason": decision.reason}
    store.save(state)

    if decision.action is not Action.SWAP:
        return decision
    current = state.get("current_run")
    if current and current.get("status") != "completed":
        logger.warning("Befejezetlen futás van (%s, %s); új csere nem indul, használd a resume parancsot.",
                       current["run_id"], current["status"])
        return decision
    if not allow_swap:
        logger.warning("Csere szükséges, de ez a futás csak ellenőriz (nincs engedélyezve).")
        return decision
    if cfg.swap_approved_source_id != active_id or cfg.delete_approved_source_id != active_id:
        logger.warning("Csere szükséges, de nincs engedély a(z) %s példányra "
                       "(SWAP_APPROVED_SOURCE_ID / DELETE_APPROVED_SOURCE_ID).", active_id)
        return decision
    with FileLock(cfg.state_dir / "swap.lock"):
        controller = SwapController(cfg, client, store)
        controller.start(approve_source=active_id, reason=decision.reason)
        await controller.run(approve_delete=cfg.delete_approved_source_id)
    return decision


async def run_monitor(cfg: MaintenanceConfig, allow_swap: bool) -> None:
    """Ütemező futtatása leállításig (Ctrl+C / SIGTERM). Egy gépen egyszerre egy példány."""
    lock = FileLock(cfg.state_dir / "monitor.lock")
    try:
        lock.acquire()
    except LockError as exc:
        logger.error("Már fut egy ütemező: %s", exc)
        return
    store = state_store(cfg)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # pragma: no cover  (Windows)
            pass

    async with RenderClient(cfg.render_api_key, cfg.render_api_base, cfg.http_timeout_seconds) as client:
        async def job() -> None:
            try:
                await check_once(cfg, client, store, allow_swap=allow_swap)
            except LockError as exc:
                logger.warning("Csere már fut: %s", exc)
            except Exception:  # noqa: BLE001 – az ütemező ne álljon le egy hiba miatt
                logger.exception("Az ellenőrzés hibával zárult")

        scheduler = AsyncIOScheduler(timezone=timezone.utc)
        scheduler.add_job(job, IntervalTrigger(seconds=cfg.check_interval_seconds),
                          id="db-check", max_instances=1, coalesce=True,
                          next_run_time=datetime.now(timezone.utc), replace_existing=True)
        scheduler.start()
        logger.info("Ütemező fut: %d mp-enként ellenőriz (csere engedélyezve: %s).",
                    cfg.check_interval_seconds, allow_swap)
        try:
            await stop.wait()
        finally:
            scheduler.shutdown(wait=False)
            lock.release()
            logger.info("Ütemező leállt.")
