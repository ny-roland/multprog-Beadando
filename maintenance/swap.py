"""Az adatbázis-példány cseréje lépésenként, folytatható módon.

A ``SwapController.run`` procedurális munkafolyamat: a ``STEPS`` lista lépéseit
sorban hajtja végre, és minden befejezett lépést azonnal rögzít az állapotfájlban.
Megszakadás után ugyanez a parancs a következő, még be nem fejezett lépéstől folytat.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.database import make_engine
from backend.models import Product
from maintenance import backup as bk
from maintenance.config import MaintenanceConfig
from maintenance.render_client import (
    RenderClient,
    ResourceNotFound,
    TransientProviderError,
    with_retries,
)
from maintenance.state import StateStore, now_iso

logger = logging.getLogger("maintenance.swap")

STEPS = (
    "preflight",
    "maintenance_on",
    "final_backup",
    "local_verify",
    "delete_old",
    "create_new",
    "wait_new",
    "restore_new",
    "switch_backend",
    "post_verify",
    "record_success",
    "maintenance_off",
)
DEPLOY_FAILED = {"build_failed", "update_failed", "canceled", "deactivated", "pre_deploy_failed"}


class SwapError(Exception):
    """A csere biztonságosan leállt; a karbantartási mód érvényben marad."""


class ApprovalError(SwapError):
    """Hiányzó vagy nem a kijelölt erőforrásra szóló engedély."""


class UncertainStateError(SwapError):
    """Nem dönthető el egyértelműen a szolgáltatói állapot – emberi döntés kell."""


def with_ssl(url: str) -> str:
    """Külső Render-kapcsolathoz ``sslmode=require`` hozzáadása, ha hiányzik."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query.setdefault("sslmode", "require")
    return urlunsplit(parts._replace(query=urlencode(query)))


async def reconcile_created_instance(client: RenderClient, owner_id: str, name: str,
                                     attempts: int = 3, delay: float = 5.0,
                                     sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
                                     ) -> str | None:
    """Megnézi, létrejött-e már a futás egyedi nevű példánya.

    Visszaad: a példány azonosítóját, ``None``-t ha biztosan nincs ilyen,
    vagy :class:`UncertainStateError`-t, ha több egyezés van (találgatás helyett leáll).
    """
    for attempt in range(attempts):
        matches = [p for p in await client.list_postgres(owner_id, name=name) if p.get("name") == name]
        if len(matches) > 1:
            raise UncertainStateError(f"{len(matches)} példány viseli a(z) {name} nevet; kézi döntés kell.")
        if matches:
            return str(matches[0]["id"])
        if attempt < attempts - 1:
            await sleep(delay)
    return None


class SwapController:
    """Egy csere futtatása a megadott szolgáltatói és helyi erőforrásokkal."""

    def __init__(self, config: MaintenanceConfig, client: RenderClient, store: StateStore,
                 backend_http: httpx.AsyncClient | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.cfg = config
        self.client = client
        self.store = store
        self.state = store.load()
        self.sleep = sleep
        self.backend = backend_http or httpx.AsyncClient(
            base_url=config.backend_public_url.rstrip("/"), timeout=config.http_timeout_seconds
        )
        self.approve_delete: str | None = None

    # --- állapotkezelés --------------------------------------------------------------
    @property
    def run_state(self) -> dict[str, Any]:
        run = self.state.get("current_run")
        if run is None:
            raise SwapError("Nincs folyamatban lévő csere.")
        return run

    def _save(self) -> None:
        self.store.save(self.state)

    def _mark(self, step: str, **data: Any) -> None:
        self.run_state["steps"][step] = now_iso()
        self.run_state.update(data)
        self._save()
        logger.info("Lépés kész: %s", step)

    def active_postgres_id(self) -> str:
        return self.state.get("active_postgres_id") or self.cfg.render_postgres_id

    def start(self, approve_source: str, reason: str) -> None:
        """Új futás nyilvántartásba vétele a kijelölt forrásra adott engedéllyel."""
        source = self.active_postgres_id()
        if not source or approve_source != source:
            raise ApprovalError(f"A csere engedélye csak a kijelölt aktív példányra szólhat ({source}).")
        current = self.state.get("current_run")
        if current and current.get("status") != "completed":
            raise SwapError(f"Már van befejezetlen futás ({current['run_id']}); használd a resume parancsot.")
        run_id = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
        self.state["current_run"] = {
            "run_id": run_id,
            "status": "running",
            "reason": reason,
            "request_id": self.cfg.maintenance_request_id,
            "started_at": now_iso(),
            "source_postgres_id": source,
            "new_postgres_name": f"{self.cfg.new_db_name_prefix}-{run_id}",
            "new_postgres_id": None,
            "create_requested": False,
            "backup_path": None,
            "steps": {},
            "error": None,
        }
        self._save()
        logger.info("Csere indul: run=%s forrás=%s ok=%s", run_id, source, reason)

    async def run(self, approve_delete: str | None = None) -> None:
        """A lépések végrehajtása (új futásnál és folytatásnál is)."""
        self.approve_delete = approve_delete
        run = self.run_state
        run["status"] = "running"
        run["error"] = None
        self._save()
        for step in STEPS:
            if step in run["steps"]:
                continue
            logger.info("Lépés indul: %s", step)
            try:
                await getattr(self, f"step_{step}")()
            except Exception as exc:
                run["status"] = "failed"
                run["error"] = f"{step}: {type(exc).__name__}: {exc}"
                self._save()
                logger.error("A csere leállt a(z) %s lépésnél: %s. A karbantartás érvényben marad; "
                             "javítás után: python -m maintenance resume", step, exc)
                raise
        run["status"] = "completed"
        run["finished_at"] = now_iso()
        self.state.setdefault("runs", []).append(
            {k: run[k] for k in ("run_id", "reason", "source_postgres_id", "new_postgres_id",
                                 "backup_path", "started_at", "finished_at")}
        )
        self.state["current_run"] = None
        self._save()
        logger.info("A csere sikeresen befejeződött (run=%s).", run["run_id"])

    # --- segédek -----------------------------------------------------------------------
    async def _api(self, operation: Callable[[], Awaitable[Any]], description: str) -> Any:
        return await with_retries(operation, self.cfg.max_retries, self.cfg.retry_base_delay_seconds,
                                  self.sleep, description)

    async def _wait_until(self, check: Callable[[], Awaitable[bool]], description: str) -> None:
        deadline = time.monotonic() + self.cfg.wait_timeout_seconds
        while True:
            if await check():
                return
            if time.monotonic() > deadline:
                raise SwapError(f"Időtúllépés: {description}")
            await self.sleep(self.cfg.poll_interval_seconds)

    async def _external_url(self, postgres_id: str) -> str:
        info = await self._api(lambda: self.client.get_connection_info(postgres_id), "kapcsolati adatok")
        return with_ssl(info["externalConnectionString"])

    async def _wait_for_connection(self, engine) -> None:
        """Az új példány külső elérése az ``available`` állapot után még késhet."""
        def can_connect() -> bool:
            try:
                with engine.connect() as conn:
                    conn.exec_driver_sql("SELECT 1")
                return True
            except OperationalError as exc:
                logger.warning("Az adatbázis még nem fogad kapcsolatot: %s", str(exc).splitlines()[0])
                return False

        async def ready() -> bool:
            return await asyncio.to_thread(can_connect)

        await self._wait_until(ready, "kapcsolódás az új adatbázishoz (ellenőrizd az IP-hozzáférést)")

    async def _deploy_and_wait(self) -> None:
        service = self.cfg.render_backend_service_id
        deploy_id = await self._api(lambda: self.client.trigger_deploy(service), "telepítés indítása")
        logger.info("Telepítés elindítva: %s", deploy_id)

        async def live() -> bool:
            deploy = await self._api(lambda: self.client.get_deploy(service, deploy_id), "telepítés állapota")
            status = deploy.get("status")
            if status in DEPLOY_FAILED:
                raise SwapError(f"A telepítés sikertelen: {status}")
            return status == "live"

        await self._wait_until(live, "a backend telepítése")
        logger.info("Telepítés kész: %s", deploy_id)

    async def _admin_status(self) -> dict:
        response = await self.backend.get("/admin/maintenance", headers={"X-Admin-Token": self.cfg.admin_token})
        response.raise_for_status()
        return response.json()

    async def _set_maintenance(self, enabled: bool) -> None:
        service = self.cfg.render_backend_service_id
        value = "true" if enabled else "false"
        await self._api(lambda: self.client.update_env_var(service, "MAINTENANCE_MODE", value),
                        "karbantartási mód beállítása")
        await self._deploy_and_wait()

        async def applied() -> bool:
            try:
                status = await self._admin_status()
            except httpx.HTTPError as exc:
                logger.warning("Backend még nem válaszol: %s", type(exc).__name__)
                return False
            if status["maintenance"] != enabled:
                return False
            return not enabled or status["active_writes"] == 0

        await self._wait_until(applied, f"karbantartási mód = {value}")

    # --- lépések -------------------------------------------------------------------------
    async def step_preflight(self) -> None:
        missing = self.cfg.missing_for_cloud()
        if missing:
            raise SwapError(f"Hiányzó beállítások: {', '.join(missing)}")
        for name, value in (("NEW_DB_PLAN", self.cfg.new_db_plan), ("NEW_DB_REGION", self.cfg.new_db_region),
                            ("NEW_DB_VERSION", self.cfg.new_db_version)):
            if not value:
                raise SwapError(f"Az új példány paraméterét kifejezetten meg kell adni: {name}")
        run = self.run_state
        await self._api(lambda: self.client.get_owner(self.cfg.render_owner_id), "munkaterület")
        await self._api(lambda: self.client.get_service(self.cfg.render_backend_service_id), "backend")
        keys = await self._api(lambda: self.client.list_env_var_keys(self.cfg.render_backend_service_id),
                               "környezeti változók")
        if "DATABASE_URL" not in keys:
            raise SwapError("A backendnek nincs DATABASE_URL beállítása.")
        source = await self._api(lambda: self.client.get_postgres(run["source_postgres_id"]), "forrás")
        if source.get("status") != "available":
            raise SwapError(f"A forrás nem elérhető (állapot: {source.get('status')}); normál csere nem indul.")
        owner = (source.get("owner") or {}).get("id") or source.get("ownerId")
        if owner and owner != self.cfg.render_owner_id:
            raise SwapError("A forrás nem a kijelölt munkaterülethez tartozik.")
        instances = await self._api(lambda: self.client.list_postgres(self.cfg.render_owner_id), "példánylista")
        free_count = sum(1 for p in instances if p.get("plan") == "free")
        if self.cfg.new_db_plan == "free" and free_count > 1:
            raise SwapError(f"{free_count} ingyenes példány van; a kvóta nem teszi lehetővé a cserét.")
        self.cfg.backup_dir.mkdir(parents=True, exist_ok=True)
        probe = self.cfg.backup_dir / ".write_test"
        probe.write_text("ok")
        probe.unlink()
        logger.info("Előfeltételek rendben: forrás=%s csomag=%s, új: %s/%s/v%s, mentési hely: %s",
                    run["source_postgres_id"], source.get("plan"), self.cfg.new_db_plan,
                    self.cfg.new_db_region, self.cfg.new_db_version, self.cfg.backup_dir.resolve())
        self._mark("preflight", single_instance_path=True)

    async def step_maintenance_on(self) -> None:
        await self._set_maintenance(True)
        self._mark("maintenance_on")

    async def step_final_backup(self) -> None:
        run = self.run_state
        engine = make_engine(await self._external_url(run["source_postgres_id"]))
        try:
            path = await asyncio.to_thread(bk.create_backup, engine, run["source_postgres_id"], self.cfg.backup_dir)
        finally:
            engine.dispose()
        bk.load_backup(path)  # azonnali olvasási ellenőrzés
        self._mark("final_backup", backup_path=str(path))

    def _verify_target_url(self) -> str:
        if self.cfg.local_verify_database_url:
            return self.cfg.local_verify_database_url
        path = (self.cfg.state_dir / f"verify_{self.run_state['run_id']}.db").resolve()
        path.unlink(missing_ok=True)  # a futás saját, nyilvántartott célja
        return f"sqlite:///{path}"

    async def step_local_verify(self) -> None:
        backup = bk.load_backup(self.run_state["backup_path"])
        engine = make_engine(self._verify_target_url())
        try:
            await asyncio.to_thread(bk.restore_backup, backup, engine)
            await asyncio.to_thread(bk.verify_restore, backup, engine)
        finally:
            engine.dispose()
        self._mark("local_verify")

    async def step_delete_old(self) -> None:
        source = self.run_state["source_postgres_id"]
        if self.approve_delete != source:
            raise ApprovalError(f"A régi példány törléséhez kifejezett engedély kell: --approve-delete {source}")
        bk.load_backup(self.run_state["backup_path"])  # csak érvényes mentés mellett törlünk
        try:
            await self._api(lambda: self.client.delete_postgres(source), "régi példány törlése")
            logger.warning("Régi példány törlése kérve: %s", source)
        except ResourceNotFound:
            logger.info("A régi példány már nem létezik: %s", source)

        async def gone() -> bool:
            try:
                await self._api(lambda: self.client.get_postgres(source), "törlés ellenőrzése")
                return False
            except ResourceNotFound:
                return True

        await self._wait_until(gone, "a régi példány törlése")
        self._mark("delete_old")

    async def step_create_new(self) -> None:
        run = self.run_state
        existing = await reconcile_created_instance(
            self.client, self.cfg.render_owner_id, run["new_postgres_name"],
            attempts=3 if run["create_requested"] else 1, sleep=self.sleep,
        )
        if existing:
            logger.info("A futás példánya már létezik, nem hozunk létre újat: %s", existing)
            self._mark("create_new", new_postgres_id=existing)
            return
        run["create_requested"] = True
        self._save()
        try:
            created = await self.client.create_postgres(
                name=run["new_postgres_name"], owner_id=self.cfg.render_owner_id,
                plan=self.cfg.new_db_plan, region=self.cfg.new_db_region, version=self.cfg.new_db_version,
                database_name=self.cfg.database_name, database_user=self.cfg.database_user,
                ip_allow_list=[c.strip() for c in self.cfg.new_db_ip_allowlist.split(",") if c.strip()],
            )
        except TransientProviderError as exc:
            logger.warning("Bizonytalan létrehozás (%s), egyeztetés a szolgáltatóval…", exc)
            existing = await reconcile_created_instance(
                self.client, self.cfg.render_owner_id, run["new_postgres_name"], sleep=self.sleep)
            if not existing:
                raise UncertainStateError(
                    "A létrehozás eredménye nem ismert; újabb példányt nem hozunk létre találgatással. "
                    "Ellenőrizd a Render felületén, majd futtasd: python -m maintenance resume") from exc
            created = {"id": existing}
        self._mark("create_new", new_postgres_id=str(created["id"]))

    async def step_wait_new(self) -> None:
        new_id = self.run_state["new_postgres_id"]

        async def available() -> bool:
            pg = await self._api(lambda: self.client.get_postgres(new_id), "új példány állapota")
            logger.info("Új példány állapota: %s", pg.get("status"))
            return pg.get("status") == "available"

        await self._wait_until(available, "az új példány elérhetővé válása")
        self._mark("wait_new")

    async def step_restore_new(self) -> None:
        backup = bk.load_backup(self.run_state["backup_path"])
        engine = make_engine(await self._external_url(self.run_state["new_postgres_id"]))
        try:
            await self._wait_for_connection(engine)
            try:
                await asyncio.to_thread(bk.restore_backup, backup, engine)
            except bk.RestoreError:
                # újrafuttatás: ha a korábbi visszaállítás teljes, nem duplikálunk
                try:
                    await asyncio.to_thread(bk.verify_restore, backup, engine)
                    logger.info("A korábbi visszaállítás teljes, nem ismételjük.")
                    self._mark("restore_new")
                    return
                except bk.VerificationError:
                    logger.warning("Félbemaradt visszaállítás a futás saját példányán: táblák törlése és újratöltés.")
                    await asyncio.to_thread(bk.clear_app_tables, engine)
                    await asyncio.to_thread(bk.restore_backup, backup, engine)
            await asyncio.to_thread(bk.verify_restore, backup, engine)
        finally:
            engine.dispose()
        self._mark("restore_new")

    async def step_switch_backend(self) -> None:
        new_id = self.run_state["new_postgres_id"]
        info = await self._api(lambda: self.client.get_connection_info(new_id), "kapcsolati adatok")
        service = self.cfg.render_backend_service_id
        await self._api(lambda: self.client.update_env_var(service, "DATABASE_URL",
                                                           info["internalConnectionString"]),
                        "DATABASE_URL frissítése")
        await self._deploy_and_wait()
        self._mark("switch_backend")

    async def step_post_verify(self) -> None:
        backup = bk.load_backup(self.run_state["backup_path"])
        status = await self._admin_status()
        if not status["maintenance"] or status["database_dialect"] != "postgresql":
            raise SwapError(f"Váratlan backend-állapot az átállás után: {status}")

        # 1. adatbázist olvasó végpont a visszaállított tartalmat adja
        response = await self.backend.get("/products")
        response.raise_for_status()
        api_products = {p["id"]: p for p in response.json()}
        for row in backup["tables"]["products"]["rows"]:
            got = api_products.get(row["id"])
            if not got or got["sku"] != row["sku"] or got["stock"] != row["stock"] \
                    or Decimal(str(got["unit_price"])) != Decimal(row["unit_price"]):
                raise SwapError(f"Az API válasza eltér a mentéstől (termék id={row['id']}).")
        if len(api_products) != len(backup["tables"]["products"]["rows"]):
            raise SwapError("Az API más számú terméket ad vissza, mint a mentés.")

        # 2. a szabály a backenden is ugyanazt adja ugyanazzal a referencia-időponttal
        rule = backup["rule_check"]
        response = await self.backend.get("/reorder-suggestions", params={
            "reference_time": rule["reference_time"], "window_days": rule["window_days"],
            "coverage_days": rule["coverage_days"]})
        response.raise_for_status()
        api_rule = [(s["product_id"], s["suggested_quantity"]) for s in response.json()["suggestions"]]
        if api_rule != [(s["product_id"], s["suggested_quantity"]) for s in rule["result"]]:
            raise SwapError("A backend szabályeredménye eltér a mentéskoritól.")

        # 3. a normál írás továbbra is tiltott
        blocked = await self.backend.post("/products", json={
            "sku": "BLOCK-CHECK", "name": "x", "category": "x", "unit_price": "0"})
        if blocked.status_code != 503:
            raise SwapError(f"Az írászár nem aktív (HTTP {blocked.status_code}).")

        # 4. ellenőrzött próbaírás közvetlenül az új adatbázisba, majd takarítás
        engine = make_engine(await self._external_url(self.run_state["new_postgres_id"]))
        sku = f"PROBE-{self.run_state['run_id']}"[:40]
        try:
            await asyncio.to_thread(self._probe_write, engine, sku)
        finally:
            engine.dispose()
        logger.info("Utóellenőrzés rendben: tartalom, szabály, írászár, próbaírás.")
        self._mark("post_verify")

    @staticmethod
    def _probe_write(engine, sku: str) -> None:
        with Session(engine) as session:
            session.execute(delete(Product).where(Product.sku == sku))
            session.add(Product(sku=sku, name="írhatósági próba", category="__probe__",
                                unit_price=Decimal("0"), stock=0, min_stock=0, lead_time_days=0))
            session.commit()
            if session.scalar(select(Product.id).where(Product.sku == sku)) is None:
                raise SwapError("A próbaírás nem olvasható vissza.")
            session.execute(delete(Product).where(Product.sku == sku))
            session.commit()

    async def step_record_success(self) -> None:
        run = self.run_state
        self.state["active_postgres_id"] = run["new_postgres_id"]
        if run.get("request_id"):
            completed = set(self.state.get("completed_requests", []))
            completed.add(run["request_id"])
            self.state["completed_requests"] = sorted(completed)
        self._mark("record_success")
        logger.info("Új aktív példány rögzítve: %s", run["new_postgres_id"])

    async def step_maintenance_off(self) -> None:
        await self._set_maintenance(False)
        self._mark("maintenance_off")
