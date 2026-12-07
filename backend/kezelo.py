import logging
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from backend.adatbazis import Kategoria, Termek
from backend.semak import JavaslatKi, KeszletModosit, OsszesitoKi, TermekKi, TermekLetrehoz
from backend.szabalyok import utanrendeles_szamol

logger = logging.getLogger(__name__)


class DuplikaltCikkszamHiba(Exception):
    pass


class TermekNemTalalhatoHiba(Exception):
    pass


class NincsElegKeszletHiba(Exception):
    pass


class KeszletKezelo:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _atalakit(self, termek: Termek) -> TermekKi:
        eredmeny = utanrendeles_szamol(
            keszlet=termek.keszlet,
            min_keszlet=termek.min_keszlet,
            napi_fogyas=termek.napi_fogyas,
            szallitasi_ido=termek.szallitasi_ido,
            egysegar=termek.egysegar,
        )
        return TermekKi(
            id=termek.id,
            cikkszam=termek.cikkszam,
            nev=termek.nev,
            kategoria=termek.kategoria.nev,
            keszlet=termek.keszlet,
            min_keszlet=termek.min_keszlet,
            napi_fogyas=termek.napi_fogyas,
            szallitasi_ido=termek.szallitasi_ido,
            egysegar=termek.egysegar,
            frissitve=termek.frissitve,
            javaslat=JavaslatKi(
                allapot=eredmeny.allapot,
                hatralevo_napok=eredmeny.hatralevo_napok,
                rendelesi_pont=eredmeny.rendelesi_pont,
                javasolt_mennyiseg=eredmeny.javasolt_mennyiseg,
                becsult_koltseg=eredmeny.becsult_koltseg,
            ),
        )

    def _kategoria_keres_vagy_ment(self, kategoria_nev: str) -> Kategoria:
        kategoria = self.session.scalar(select(Kategoria).where(Kategoria.nev == kategoria_nev))
        if kategoria is None:
            kategoria = Kategoria(nev=kategoria_nev)
            self.session.add(kategoria)
            self.session.flush()
        return kategoria

    def termekek_listaz(self, allapot: str | None = None, kategoria: str | None = None) -> list[TermekKi]:
        utasitas = select(Termek).order_by(Termek.id)
        if kategoria:
            utasitas = utasitas.join(Kategoria).where(Kategoria.nev == kategoria)
        termekek = list(self.session.scalars(utasitas).all())
        lista = [self._atalakit(t) for t in termekek]
        if allapot:
            keresett = allapot.upper()
            lista = [t for t in lista if t.javaslat.allapot == keresett]
        return lista

    def termek_leker(self, termek_id: int) -> TermekKi:
        termek = self.session.get(Termek, termek_id)
        if termek is None:
            raise TermekNemTalalhatoHiba(f"Nincs ilyen termék (id={termek_id}).")
        return self._atalakit(termek)

    def termek_hozzaad(self, adat: TermekLetrehoz) -> TermekKi:
        utanrendeles_szamol(
            keszlet=adat.keszlet,
            min_keszlet=adat.min_keszlet,
            napi_fogyas=adat.napi_fogyas,
            szallitasi_ido=adat.szallitasi_ido,
            egysegar=adat.egysegar,
        )
        try:
            kategoria = self._kategoria_keres_vagy_ment(adat.kategoria)
            uj_termek = Termek(
                cikkszam=adat.cikkszam,
                nev=adat.nev,
                kategoria_id=kategoria.id,
                keszlet=adat.keszlet,
                min_keszlet=adat.min_keszlet,
                napi_fogyas=adat.napi_fogyas,
                szallitasi_ido=adat.szallitasi_ido,
                egysegar=adat.egysegar,
            )
            self.session.add(uj_termek)
            self.session.commit()
            self.session.refresh(uj_termek)
            logger.info("Termék mentve: %s", uj_termek.cikkszam)
            return self._atalakit(uj_termek)
        except IntegrityError:
            self.session.rollback()
            logger.warning("Már létező cikkszám: %s", adat.cikkszam)
            raise DuplikaltCikkszamHiba(f"A(z) {adat.cikkszam} cikkszám már foglalt.")
        except SQLAlchemyError:
            self.session.rollback()
            logger.exception("Hiba a termék mentése közben.")
            raise

    def keszlet_modosit(self, termek_id: int, adat: KeszletModosit) -> TermekKi:
        termek = self.session.get(Termek, termek_id)
        if termek is None:
            raise TermekNemTalalhatoHiba(f"Nincs ilyen termék (id={termek_id}).")

        uj_mennyiseg = termek.keszlet + adat.valtozas
        if uj_mennyiseg < 0:
            raise NincsElegKeszletHiba("A készlet nem mehet 0 alá.")

        try:
            termek.keszlet = uj_mennyiseg
            self.session.commit()
            self.session.refresh(termek)
            logger.info("Készlet frissítve (id=%s): %s db", termek.id, termek.keszlet)
            return self._atalakit(termek)
        except SQLAlchemyError:
            self.session.rollback()
            logger.exception("Hiba a készlet frissítésekor.")
            raise

    def osszesito(self) -> OsszesitoKi:
        termekek = self.termekek_listaz()
        kritikus = sum(1 for t in termekek if t.javaslat.allapot == "KRITIKUS")
        figyelmeztetes = sum(1 for t in termekek if t.javaslat.allapot == "FIGYELMEZTETES")
        rendben = sum(1 for t in termekek if t.javaslat.allapot == "RENDBEN")
        keszlet_ertek = round(sum(t.keszlet * t.egysegar for t in termekek), 2)
        rendeles_koltseg = round(sum(t.javaslat.becsult_koltseg for t in termekek), 2)
        return OsszesitoKi(
            osszes_termek=len(termekek),
            kritikus_db=kritikus,
            figyelmeztetes_db=figyelmeztetes,
            rendben_db=rendben,
            teljes_keszlet_ertek=keszlet_ertek,
            osszes_rendelesi_koltseg=rendeles_koltseg,
        )


def mintaadatok_betolt(session: Session) -> None:
    if session.scalar(select(Termek.id).limit(1)) is not None:
        return
    kezelo = KeszletKezelo(session)
    mintak = [
        TermekLetrehoz(cikkszam="HW-001", nev="NVMe SSD 1TB", kategoria="Hardver", keszlet=4, min_keszlet=6, napi_fogyas=2.0, szallitasi_ido=4, egysegar=28500),
        TermekLetrehoz(cikkszam="HW-002", nev="DDR5 RAM 16GB", kategoria="Hardver", keszlet=12, min_keszlet=5, napi_fogyas=3.5, szallitasi_ido=4, egysegar=19900),
        TermekLetrehoz(cikkszam="PER-101", nev="Mechanikus billentyűzet", kategoria="Periféria", keszlet=25, min_keszlet=8, napi_fogyas=1.2, szallitasi_ido=3, egysegar=24000),
        TermekLetrehoz(cikkszam="NET-201", nev="Cat6 UTP kábel 5m", kategoria="Hálózat", keszlet=3, min_keszlet=10, napi_fogyas=4.0, szallitasi_ido=2, egysegar=1800),
    ]
    for m in mintak:
        kezelo.termek_hozzaad(m)
