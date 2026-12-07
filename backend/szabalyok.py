from dataclasses import dataclass
import math


@dataclass
class RendelesiJavaslat:
    allapot: str
    hatralevo_napok: float | None
    rendelesi_pont: int
    javasolt_mennyiseg: int
    becsult_koltseg: float


def utanrendeles_szamol(
    keszlet: int,
    min_keszlet: int,
    napi_fogyas: float,
    szallitasi_ido: int,
    egysegar: float,
) -> RendelesiJavaslat:
    if keszlet < 0 or min_keszlet < 0:
        raise ValueError("A készlet nem lehet negatív.")
    if napi_fogyas < 0:
        raise ValueError("A napi fogyás nem lehet negatív.")
    if szallitasi_ido < 1:
        raise ValueError("A szállítási idő legalább 1 nap legyen.")
    if egysegar <= 0:
        raise ValueError("Az egységárnak pozitívnak kell lennie.")

    biztonsagi_tartalek = math.ceil(napi_fogyas * szallitasi_ido)
    rendelesi_pont = max(min_keszlet, biztonsagi_tartalek)
    cel_keszlet = rendelesi_pont + math.ceil(napi_fogyas * 7)

    if napi_fogyas == 0:
        hatralevo_napok = None
    else:
        hatralevo_napok = round(keszlet / napi_fogyas, 2)

    if keszlet <= min_keszlet or (hatralevo_napok is not None and hatralevo_napok <= szallitasi_ido):
        allapot = "KRITIKUS"
    elif keszlet <= rendelesi_pont:
        allapot = "FIGYELMEZTETES"
    else:
        allapot = "RENDBEN"

    if allapot in {"KRITIKUS", "FIGYELMEZTETES"}:
        javasolt_mennyiseg = max(1, cel_keszlet - keszlet)
    else:
        javasolt_mennyiseg = 0

    becsult_koltseg = round(javasolt_mennyiseg * egysegar, 2)

    return RendelesiJavaslat(
        allapot=allapot,
        hatralevo_napok=hatralevo_napok,
        rendelesi_pont=rendelesi_pont,
        javasolt_mennyiseg=javasolt_mennyiseg,
        becsult_koltseg=becsult_koltseg,
    )
