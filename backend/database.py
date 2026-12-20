"""SQLAlchemy motor, Session-gyár és a FastAPI adatbázis-függősége."""
from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.config import get_settings, normalize_database_url


class Base(DeclarativeBase):
    """Az összes ORM-modell közös őse."""


def make_engine(url: str) -> Engine:
    """Motor létrehozása tetszőleges címhez (backend, teszt, karbantartó)."""
    url = normalize_database_url(url)
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


@lru_cache
def get_engine() -> Engine:
    """A backend motorja (lusta létrehozás, hogy a tesztek felülírhassák)."""
    return make_engine(get_settings().sqlalchemy_url)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    """Session-gyár a backend motorjához."""
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI-függőség: kérésenként egy Session, a végén mindig lezárva.

    A véglegesítést (commit) és a visszagörgetést (rollback) a szolgáltatásréteg
    végzi; itt csak biztonsági visszagörgetés történik nem kezelt hiba esetén.
    """
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db(engine: Engine | None = None) -> None:
    """Létrehozza a hiányzó táblákat."""
    from backend import models  # noqa: F401  (modellek regisztrálása)

    Base.metadata.create_all(engine or get_engine())
