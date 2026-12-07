from contextlib import asynccontextmanager
import logging
import os
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session
from backend.adatbazis import Base, engine, get_session
from backend.kezelo import (
    DuplikaltCikkszamHiba,
    KeszletKezelo,
    NincsElegKeszletHiba,
    TermekNemTalalhatoHiba,
    mintaadatok_betolt,
)
from backend.semak import KarbantartasAllapot, KeszletModosit, OsszesitoKi, TermekKi, TermekLetrehoz

logging.basicConfig(
    level=getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


def karbantartas_fut() -> bool:
    return os.environ.get("KARBANTARTAS_AKTIV", "false").strip().lower() in {"1", "true", "yes"}


def iras_engedelyezve() -> None:
    if karbantartas_fut():
        raise HTTPException(status_code=503, detail="Karbantartás folyamatban, az írás ideiglenesen tiltva.")


def token_ellenoriz(x_karbantartas_token: str | None = Header(default=None)) -> None:
    elvart = os.environ.get("KARBANTARTAS_TOKEN", "titkos-token-123")
    if not x_karbantartas_token or x_karbantartas_token != elvart:
        raise HTTPException(status_code=401, detail="Hibás karbantartási token.")


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        mintaadatok_betolt(session)
    logger.info("A backend elindult.")
    yield
    engine.dispose()


app = FastAPI(title="Készletfigyelő API", lifespan=lifespan)


def get_kezelo(session: Session = Depends(get_session)) -> KeszletKezelo:
    return KeszletKezelo(session)


@app.get("/health")
def allapot(session: Session = Depends(get_session)) -> dict[str, object]:
    session.execute(text("SELECT 1"))
    return {"status": "ok", "karbantartas": karbantartas_fut()}


@app.post("/admin/karbantartas", dependencies=[Depends(token_ellenoriz)])
def karbantartas_kapcsol(adat: KarbantartasAllapot) -> dict[str, bool]:
    os.environ["KARBANTARTAS_AKTIV"] = "true" if adat.aktiv else "false"
    logger.warning("Karbantartási mód állapota: %s", adat.aktiv)
    return {"karbantartas": karbantartas_fut()}


@app.get("/termekek", response_model=list[TermekKi])
def listaz(
    allapot: str | None = Query(default=None),
    kategoria: str | None = Query(default=None),
    kezelo: KeszletKezelo = Depends(get_kezelo),
) -> list[TermekKi]:
    return kezelo.termekek_listaz(allapot=allapot, kategoria=kategoria)


@app.get("/termekek/osszesito", response_model=OsszesitoKi)
def osszesito(kezelo: KeszletKezelo = Depends(get_kezelo)) -> OsszesitoKi:
    return kezelo.osszesito()


@app.get("/termekek/{termek_id}", response_model=TermekKi)
def egy_termek(termek_id: int, kezelo: KeszletKezelo = Depends(get_kezelo)) -> TermekKi:
    try:
        return kezelo.termek_leker(termek_id)
    except TermekNemTalalhatoHiba as hiba:
        raise HTTPException(status_code=404, detail=str(hiba))


@app.post("/termekek", response_model=TermekKi, status_code=201, dependencies=[Depends(iras_engedelyezve)])
def uj_termek(adat: TermekLetrehoz, kezelo: KeszletKezelo = Depends(get_kezelo)) -> TermekKi:
    try:
        return kezelo.termek_hozzaad(adat)
    except DuplikaltCikkszamHiba as hiba:
        raise HTTPException(status_code=409, detail=str(hiba))
    except ValueError as hiba:
        raise HTTPException(status_code=422, detail=str(hiba))


@app.patch("/termekek/{termek_id}/keszlet", response_model=TermekKi, dependencies=[Depends(iras_engedelyezve)])
def keszlet_modosit(
    termek_id: int,
    adat: KeszletModosit,
    kezelo: KeszletKezelo = Depends(get_kezelo),
) -> TermekKi:
    try:
        return kezelo.keszlet_modosit(termek_id, adat)
    except TermekNemTalalhatoHiba as hiba:
        raise HTTPException(status_code=404, detail=str(hiba))
    except NincsElegKeszletHiba as hiba:
        raise HTTPException(status_code=400, detail=str(hiba))
