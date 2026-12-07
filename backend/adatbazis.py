import os
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker
from datetime import datetime, timezone

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


class Base(DeclarativeBase):
    pass


class Kategoria(Base):
    __tablename__ = "kategoriak"

    id: Mapped[int] = mapped_column(primary_key=True)
    nev: Mapped[str] = mapped_column(String(80), unique=True)
    termekek: Mapped[list["Termek"]] = relationship(back_populates="kategoria")


class Termek(Base):
    __tablename__ = "termekek"

    id: Mapped[int] = mapped_column(primary_key=True)
    cikkszam: Mapped[str] = mapped_column(String(40), unique=True)
    nev: Mapped[str] = mapped_column(String(120))
    keszlet: Mapped[int] = mapped_column(Integer)
    min_keszlet: Mapped[int] = mapped_column(Integer)
    napi_fogyas: Mapped[float] = mapped_column(Float)
    szallitasi_ido: Mapped[int] = mapped_column(Integer, default=3)
    egysegar: Mapped[float] = mapped_column(Float)
    frissitve: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    kategoria_id: Mapped[int] = mapped_column(ForeignKey("kategoriak.id"))
    kategoria: Mapped[Kategoria] = relationship(back_populates="termekek")


def db_url_javit(url: str) -> str:
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def motor_letrehoz(db_url: str | None = None):
    nyers_url = db_url or os.environ.get("DATABASE_URL", "sqlite+pysqlite:///./keszlet.db")
    url = db_url_javit(nyers_url)
    kapcsolat_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    motor = create_engine(url, connect_args=kapcsolat_args)

    if url.startswith("sqlite"):
        @event.listens_for(motor, "connect")
        def idegen_kulcsok(kapcsolat, _):
            kurzor = kapcsolat.cursor()
            kurzor.execute("PRAGMA foreign_keys = ON")
            kurzor.close()

    return motor


engine = motor_letrehoz()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
