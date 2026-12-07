from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class TermekLetrehoz(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    cikkszam: str = Field(min_length=2, max_length=40)
    nev: str = Field(min_length=1, max_length=120)
    kategoria: str = Field(min_length=1, max_length=80)
    keszlet: int = Field(ge=0)
    min_keszlet: int = Field(ge=0)
    napi_fogyas: float = Field(ge=0.0)
    szallitasi_ido: int = Field(default=3, ge=1)
    egysegar: float = Field(gt=0.0)


class KeszletModosit(BaseModel):
    valtozas: int


class JavaslatKi(BaseModel):
    allapot: str
    hatralevo_napok: float | None
    rendelesi_pont: int
    javasolt_mennyiseg: int
    becsult_koltseg: float


class TermekKi(BaseModel):
    id: int
    cikkszam: str
    nev: str
    kategoria: str
    keszlet: int
    min_keszlet: int
    napi_fogyas: float
    szallitasi_ido: int
    egysegar: float
    frissitve: datetime
    javaslat: JavaslatKi


class OsszesitoKi(BaseModel):
    osszes_termek: int
    kritikus_db: int
    figyelmeztetes_db: int
    rendben_db: int
    teljes_keszlet_ertek: float
    osszes_rendelesi_koltseg: float


class KarbantartasAllapot(BaseModel):
    aktiv: bool
