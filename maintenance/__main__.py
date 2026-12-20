"""A karbantartó vezérlő parancssori belépési pontja.

Parancsok::

    python -m maintenance check                    # egyszeri állapotellenőrzés
    python -m maintenance monitor [--allow-swap]   # időzített ellenőrzés
    python -m maintenance swap --approve-source ID --approve-delete ID
    python -m maintenance resume --approve-delete ID
    python -m maintenance status                   # futási állapot kiírása
    python -m maintenance backup                   # mentés az aktív példányról
    python -m maintenance restore-test --backup FÁJL [--target-url URL]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from backend.database import make_engine
from backend.logging_config import setup_logging
from maintenance import backup as bk
from maintenance.config import MaintenanceConfig
from maintenance.monitor import check_once, run_monitor, state_store
from maintenance.render_client import RenderClient
from maintenance.state import FileLock
from maintenance.swap import SwapController, with_ssl

logger = logging.getLogger("maintenance")


async def _swap(cfg: MaintenanceConfig, approve_source: str | None, approve_delete: str | None,
                resume: bool) -> None:
    store = state_store(cfg)
    with FileLock(cfg.state_dir / "swap.lock"):
        async with RenderClient(cfg.render_api_key, cfg.render_api_base, cfg.http_timeout_seconds) as client:
            controller = SwapController(cfg, client, store)
            if not resume:
                controller.start(approve_source=approve_source or "", reason="kézi vezérlőparancs")
            await controller.run(approve_delete=approve_delete)


async def _check(cfg: MaintenanceConfig) -> None:
    async with RenderClient(cfg.render_api_key, cfg.render_api_base, cfg.http_timeout_seconds) as client:
        await check_once(cfg, client, state_store(cfg), allow_swap=False)


async def _backup(cfg: MaintenanceConfig) -> None:
    store = state_store(cfg)
    active = store.load().get("active_postgres_id") or cfg.render_postgres_id
    async with RenderClient(cfg.render_api_key, cfg.render_api_base, cfg.http_timeout_seconds) as client:
        info = await client.get_connection_info(active)
    engine = make_engine(with_ssl(info["externalConnectionString"]))
    try:
        path = await asyncio.to_thread(bk.create_backup, engine, active, cfg.backup_dir)
    finally:
        engine.dispose()
    print(path)


def _restore_test(backup_path: str, target_url: str) -> None:
    backup = bk.load_backup(backup_path)
    engine = make_engine(target_url)
    try:
        bk.restore_backup(backup, engine)
        report = bk.verify_restore(backup, engine)
    finally:
        engine.dispose()
    print("\n".join(report.checks))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m maintenance", description="Adatbázis-karbantartó vezérlő")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="egyszeri állapotellenőrzés")
    mon = sub.add_parser("monitor", help="időzített ellenőrzés")
    mon.add_argument("--allow-swap", action="store_true",
                     help="engedélyezett (SWAP_/DELETE_APPROVED_SOURCE_ID) esetben cserét is indíthat")
    swap = sub.add_parser("swap", help="csere indítása kézi paranccsal")
    swap.add_argument("--approve-source", required=True, help="a cserélendő példány azonosítója")
    swap.add_argument("--approve-delete", help="a törölhető régi példány azonosítója")
    res = sub.add_parser("resume", help="megszakadt csere folytatása")
    res.add_argument("--approve-delete", help="a törölhető régi példány azonosítója")
    sub.add_parser("status", help="futási állapot")
    sub.add_parser("backup", help="mentés az aktív példányról")
    rt = sub.add_parser("restore-test", help="próbavisszaállítás és ellenőrzés")
    rt.add_argument("--backup", required=True)
    rt.add_argument("--target-url", default="sqlite:///./maintenance_state/restore_test.db")
    args = parser.parse_args(argv)

    cfg = MaintenanceConfig()
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    setup_logging("INFO", str(cfg.state_dir / "maintenance.log"))
    try:
        if args.command == "check":
            asyncio.run(_check(cfg))
        elif args.command == "monitor":
            asyncio.run(run_monitor(cfg, allow_swap=args.allow_swap))
        elif args.command == "swap":
            asyncio.run(_swap(cfg, args.approve_source, args.approve_delete, resume=False))
        elif args.command == "resume":
            asyncio.run(_swap(cfg, None, args.approve_delete, resume=True))
        elif args.command == "status":
            print(json.dumps(state_store(cfg).load(), ensure_ascii=False, indent=2))
        elif args.command == "backup":
            asyncio.run(_backup(cfg))
        elif args.command == "restore-test":
            _restore_test(args.backup, args.target_url)
    except Exception as exc:  # noqa: BLE001
        logger.error("Hiba: %s", exc, exc_info=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
