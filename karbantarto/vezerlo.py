import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
from typing import Any
from apscheduler.schedulers.blocking import BlockingScheduler
from dotenv import load_dotenv
import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from backend.adatbazis import Base, Kategoria, Termek, db_url_javit, motor_letrehoz
from backend.szabalyok import utanrendeles_szamol

load_dotenv(override=False)

logger = logging.getLogger("karbantarto")


class KarbantartasHiba(Exception):
    pass


def csere_szukseges(
    db_adat: dict[str, Any],
    most_utc: datetime,
    tervezett_utc: datetime | None,
    utolso_kesz_id: str | None,
) -> tuple[bool, str]:
    peldany_id = str(db_adat.get("id", ""))
    if utolso_kesz_id and peldany_id == utolso_kesz_id:
        return False, "Ez a példány már korábban cserélve lett."

    allapot = str(db_adat.get("status", "")).lower()
    if allapot in {"creating", "updating", "suspended"}:
        return False, f"A példány állapota ({allapot}) miatt most nem cserélhető."

    lejarat_szoveg = db_adat.get("expiresAt") or db_adat.get("expires_at")
    if lejarat_szoveg:
        lejarat = datetime.fromisoformat(str(lejarat_szoveg).replace("Z", "+00:00")).astimezone(timezone.utc)
        if lejarat - most_utc <= timedelta(days=3):
            return True, f"Hamarosan lejár: {lejarat.isoformat()}"

    if tervezett_utc is not None and most_utc >= tervezett_utc:
        return True, f"Elérkezett a tervezett csere ideje: {tervezett_utc.isoformat()}"

    return False, "Nincs szükség cserére."


class RenderKliens:
    def __init__(self, api_kulcs: str) -> None:
        self.api_kulcs = api_kulcs
        self.alap_url = "https://api.render.com/v1"

    def _fejlec(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_kulcs}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def _keres(self, metodus: str, utvonal: str, adat: dict[str, Any] | list[Any] | None = None) -> Any:
        async with httpx.AsyncClient(base_url=self.alap_url, timeout=15.0, headers=self._fejlec()) as client:
            for probalkozas in range(1, 4):
                try:
                    valasz = await client.request(metodus, utvonal, json=adat)
                    if valasz.status_code in {401, 403}:
                        raise KarbantartasHiba(f"Jogosultsági vagy kvótahiba ({valasz.status_code}).")
                    if valasz.status_code in {429, 502, 503, 504} and probalkozas < 3:
                        await asyncio.sleep(2 * probalkozas)
                        continue
                    valasz.raise_for_status()
                    if valasz.status_code == 204 or not valasz.text:
                        return {}
                    return valasz.json()
                except httpx.TimeoutException as hiba:
                    if probalkozas == 3:
                        raise KarbantartasHiba(f"Időtúllépés: {metodus} {utvonal}") from hiba
                    await asyncio.sleep(2 * probalkozas)
                except httpx.HTTPStatusError as hiba:
                    raise KarbantartasHiba(f"Render API hiba ({hiba.response.status_code}): {hiba.response.text}") from hiba

    async def postgres_leker(self, db_id: str) -> dict[str, Any]:
        return await self._keres("GET", f"/postgres/{db_id}")

    async def postgres_lista(self) -> list[dict[str, Any]]:
        adat = await self._keres("GET", "/postgres")
        return adat if isinstance(adat, list) else []

    async def kapcsolat_leker(self, db_id: str) -> dict[str, Any]:
        return await self._keres("GET", f"/postgres/{db_id}/connection-info")

    async def postgres_letrehoz(self, nev: str, owner_id: str, plan: str, region: str, version: str) -> dict[str, Any]:
        return await self._keres(
            "POST",
            "/postgres",
            {"name": nev, "ownerId": owner_id, "plan": plan, "region": region, "version": version},
        )

    async def postgres_torol(self, db_id: str) -> None:
        await self._keres("DELETE", f"/postgres/{db_id}")

    async def env_leker(self, service_id: str) -> list[dict[str, str]]:
        nyers = await self._keres("GET", f"/services/{service_id}/env-vars")
        eredmeny = []
        if isinstance(nyers, list):
            for elem in nyers:
                obj = elem.get("envVar", elem)
                if "key" in obj and "value" in obj:
                    eredmeny.append({"key": str(obj["key"]), "value": str(obj["value"])})
        return eredmeny

    async def env_frissit(self, service_id: str, valtozok: list[dict[str, str]]) -> Any:
        return await self._keres("PUT", f"/services/{service_id}/env-vars", valtozok)

    async def deploy_indit(self, service_id: str) -> dict[str, Any]:
        return await self._keres("POST", f"/services/{service_id}/deploys", {"clearCache": "do_not_clear"})


def mentes_keszit(forras_db_url: str, mentes_mappa: Path, forras_id: str) -> Path:
    mentes_mappa.mkdir(parents=True, exist_ok=True)
    most = datetime.now(timezone.utc)
    fajl = mentes_mappa / f"mentes_{forras_id}_{most.strftime('%Y%m%d_%H%M%S')}.json"

    motor = motor_letrehoz(forras_db_url)
    try:
        with Session(motor) as session:
            kategoriak = list(session.scalars(select(Kategoria).order_by(Kategoria.id)).all())
            termekek = list(session.scalars(select(Termek).order_by(Termek.id)).all())

            mentett_adat = {
                "keszult_utc": most.isoformat(),
                "forras_id": forras_id,
                "kategoriak": [{"id": k.id, "nev": k.nev} for k in kategoriak],
                "termekek": [
                    {
                        "id": t.id,
                        "cikkszam": t.cikkszam,
                        "nev": t.nev,
                        "kategoria_id": t.kategoria_id,
                        "keszlet": t.keszlet,
                        "min_keszlet": t.min_keszlet,
                        "napi_fogyas": t.napi_fogyas,
                        "szallitasi_ido": t.szallitasi_ido,
                        "egysegar": t.egysegar,
                        "frissitve": t.frissitve.isoformat(),
                    }
                    for t in termekek
                ],
            }
    finally:
        motor.dispose()

    fajl.write_text(json.dumps(mentett_adat, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Mentés kész: %s (%d termék)", fajl.name, len(mentett_adat["termekek"]))
    return fajl


def mentes_visszaallit_es_ellenoriz(mentes_fajl: Path, cel_db_url: str, urites: bool = True) -> int:
    if not mentes_fajl.exists():
        raise KarbantartasHiba(f"Hiányzó mentési fájl: {mentes_fajl}")

    adat = json.loads(mentes_fajl.read_text(encoding="utf-8"))
    kategoriak = adat.get("kategoriak")
    termekek = adat.get("termekek")
    if not isinstance(kategoriak, list) or not isinstance(termekek, list):
        raise KarbantartasHiba("Hibás mentési fájl formátum.")

    motor = motor_letrehoz(cel_db_url)
    try:
        if urites:
            Base.metadata.drop_all(motor)
        Base.metadata.create_all(motor)

        with Session(motor) as session:
            darab = session.scalar(select(func.count(Termek.id))) or 0
            if darab > 0:
                raise KarbantartasHiba("A céladatbázis nem üres.")

            for k in kategoriak:
                session.add(Kategoria(id=int(k["id"]), nev=str(k["nev"])))
            session.flush()

            for t in termekek:
                session.add(
                    Termek(
                        id=int(t["id"]),
                        cikkszam=str(t["cikkszam"]),
                        nev=str(t["nev"]),
                        kategoria_id=int(t["kategoria_id"]),
                        keszlet=int(t["keszlet"]),
                        min_keszlet=int(t["min_keszlet"]),
                        napi_fogyas=float(t["napi_fogyas"]),
                        szallitasi_ido=int(t["szallitasi_ido"]),
                        egysegar=float(t["egysegar"]),
                        frissitve=datetime.fromisoformat(str(t["frissitve"])),
                    )
                )
            session.commit()

            visszaolvasott = list(session.scalars(select(Termek).order_by(Termek.id)).all())
            if len(visszaolvasott) != len(termekek):
                raise KarbantartasHiba("Nem egyezik a visszaállított rekordok száma.")

            for t in visszaolvasott:
                if t.kategoria is None:
                    raise KarbantartasHiba(f"Hiányzó kategória kapcsolat: {t.cikkszam}")
                utanrendeles_szamol(t.keszlet, t.min_keszlet, t.napi_fogyas, t.szallitasi_ido, t.egysegar)

        logger.info("Visszaállítás ellenőrizve (%d termék).", len(termekek))
        return len(termekek)
    finally:
        motor.dispose()


class AdatbazisKarbantarto:
    def __init__(self) -> None:
        self.render_kulcs = os.environ.get("RENDER_API_KEY", "").strip()
        self.service_id = os.environ.get("RENDER_SERVICE_ID", "").strip()
        self.postgres_id = os.environ.get("RENDER_POSTGRES_ID", "").strip()
        self.owner_id = os.environ.get("RENDER_OWNER_ID", "").strip()
        self.api_url = os.environ.get("API_URL", "http://127.0.0.1:8000").rstrip("/")
        self.forras_db_url = os.environ.get("DATABASE_URL", "").strip()
        self.ellenorzo_db_url = os.environ.get("VERIFY_DATABASE_URL", "sqlite+pysqlite:///./ellenorzes.db").strip()
        self.token = os.environ.get("KARBANTARTAS_TOKEN", "").strip()
        self.mentes_mappa = Path(os.environ.get("BACKUP_DIR", "./mentesek")).resolve()
        self.allapot_fajl = Path("./allapot.json").resolve()
        self.plan = os.environ.get("DB_PLAN", "free").strip()
        self.region = os.environ.get("DB_REGION", "frankfurt").strip()
        self.version = os.environ.get("DB_VERSION", "16").strip()
        self.engedelyezve = os.environ.get("CSERE_ENGEDELYEZVE", "false").lower() == "true"
        self.torles_engedelyezve = os.environ.get("REGI_TORLES_ENGEDELYEZVE", "false").lower() == "true"

        tervezett_szoveg = os.environ.get("TERVEZETT_CSERE_UTC", "").strip()
        self.tervezett_utc = (
            datetime.fromisoformat(tervezett_szoveg.replace("Z", "+00:00")).astimezone(timezone.utc)
            if tervezett_szoveg
            else None
        )
        self.render = RenderKliens(self.render_kulcs)

    def _allapot_olvas(self) -> dict[str, Any]:
        if self.allapot_fajl.exists():
            return json.loads(self.allapot_fajl.read_text(encoding="utf-8"))
        return {}

    def _allapot_ment(self, adat: dict[str, Any]) -> None:
        self.allapot_fajl.write_text(json.dumps(adat, ensure_ascii=False, indent=2), encoding="utf-8")

    async def _backend_karbantartas_kapcsol(self, aktiv: bool) -> None:
        if not self.api_url or not self.token:
            return
        async with httpx.AsyncClient(base_url=self.api_url, timeout=10.0) as client:
            r = await client.post(
                "/admin/karbantartas",
                json={"aktiv": aktiv},
                headers={"X-Karbantartas-Token": self.token},
            )
            r.raise_for_status()

    async def _varakozas_peldanyra(self, db_id: str) -> None:
        for _ in range(30):
            info = await self.render.postgres_leker(db_id)
            if str(info.get("status", "")).lower() == "available":
                return
            await asyncio.sleep(10)
        raise KarbantartasHiba("Az új adatbázis nem vált elérhetővé időben.")

    async def futtat(self, azonnali: bool = False) -> bool:
        allapot = self._allapot_olvas()
        if allapot.get("folyamatban"):
            raise KarbantartasHiba("Korábbi félbeszakadt futás található az allapot.json fájlban.")

        if not self.render_kulcs or not self.postgres_id:
            raise KarbantartasHiba("Hiányzó RENDER_API_KEY vagy RENDER_POSTGRES_ID.")

        db_info = await self.render.postgres_leker(self.postgres_id)
        most = datetime.now(timezone.utc)
        kell, indok = csere_szukseges(db_info, most, self.tervezett_utc, allapot.get("utolso_kesz_id"))
        logger.info("Ellenőrzés (%s): csere=%s (%s)", self.postgres_id, kell, indok)

        if not kell and not azonnali:
            return False
        if not self.engedelyezve:
            logger.warning("A csere szükséges lenne, de CSERE_ENGEDELYEZVE=false.")
            return False

        allapot.update({"folyamatban": True, "lepes": "indult", "forras_id": self.postgres_id})
        self._allapot_ment(allapot)

        try:
            await self._backend_karbantartas_kapcsol(True)
            mentes_fajl = mentes_keszit(self.forras_db_url, self.mentes_mappa, self.postgres_id)
            allapot.update({"lepes": "mentes_kesz", "mentes_fajl": str(mentes_fajl)})
            self._allapot_ment(allapot)

            if self.plan == "free":
                mentes_visszaallit_es_ellenoriz(mentes_fajl, self.ellenorzo_db_url)
                if not self.torles_engedelyezve:
                    raise KarbantartasHiba("Free csomagnál a régi példány törléséhez REGI_TORLES_ENGEDELYEZVE=true kell.")
                await self.render.postgres_torol(self.postgres_id)
                allapot["lepes"] = "regi_torolve"
                self._allapot_ment(allapot)

            uj_nev = f"keszlet-db-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}"
            try:
                uj = await self.render.postgres_letrehoz(uj_nev, self.owner_id, self.plan, self.region, self.version)
            except KarbantartasHiba:
                lista = await self.render.postgres_lista()
                uj = next((d for d in lista if d.get("name") == uj_nev), None)
                if not uj:
                    raise

            uj_id = str(uj["id"])
            allapot.update({"lepes": "uj_letrehozva", "cel_id": uj_id})
            self._allapot_ment(allapot)

            await self._varakozas_peldanyra(uj_id)
            kapcs = await self.render.kapcsolat_leker(uj_id)
            uj_url = db_url_javit(str(kapcs.get("externalConnectionString") or kapcs.get("internalConnectionString")))

            mentes_visszaallit_es_ellenoriz(mentes_fajl, uj_url)

            if self.service_id:
                valtozok = await self.render.env_leker(self.service_id)
                friss = [v for v in valtozok if v["key"] not in {"DATABASE_URL", "KARBANTARTAS_AKTIV"}]
                friss.append({"key": "DATABASE_URL", "value": uj_url})
                friss.append({"key": "KARBANTARTAS_AKTIV", "value": "false"})
                await self.render.env_frissit(self.service_id, friss)
                await self.render.deploy_indit(self.service_id)

            allapot.update({"folyamatban": False, "lepes": "kesz", "utolso_kesz_id": uj_id})
            self._allapot_ment(allapot)
            await self._backend_karbantartas_kapcsol(False)
            logger.info("Adatbázis-csere kész, új példány: %s", uj_id)
            return True
        except Exception:
            logger.exception("Hiba a csere közben, a karbantartási mód aktív maradt.")
            raise


def egyszeri_futas(azonnali: bool = False) -> int:
    karbantarto = AdatbazisKarbantarto()
    try:
        asyncio.run(karbantarto.futtat(azonnali=azonnali))
        return 0
    except Exception as hiba:
        logger.error("Sikertelen karbantartás: %s", hiba)
        return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s | %(name)s | %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--schedule", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    if args.schedule:
        idokoz = int(os.environ.get("ELLENORZES_IDOKOZ", "3600"))
        scheduler = BlockingScheduler(timezone="UTC")
        scheduler.add_job(
            egyszeri_futas,
            "interval",
            seconds=idokoz,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(timezone.utc),
        )
        try:
            scheduler.start()
        except KeyboardInterrupt:
            scheduler.shutdown()
    else:
        raise SystemExit(egyszeri_futas(azonnali=args.force))
