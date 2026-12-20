"""A backend környezetfüggő beállításai (.env vagy környezeti változók)."""
from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(url: str) -> str:
    """A Render által adott ``postgres://`` / ``postgresql://`` címet psycopg 3-ra állítja.

    >>> normalize_database_url("postgres://u:p@h/db")
    'postgresql+psycopg://u:p@h/db'
    """
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


class Settings(BaseSettings):
    """Backend-beállítások. Titok nem kerül a kódba, csak a környezetbe."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: str = "sqlite:///./local.db"
    maintenance_mode: bool = False
    admin_token: str = ""
    create_tables_on_startup: bool = True
    log_level: str = "INFO"

    @property
    def sqlalchemy_url(self) -> str:
        """Az SQLAlchemy számára használható kapcsolati cím."""
        return normalize_database_url(self.database_url)


@lru_cache
def get_settings() -> Settings:
    """Egyszer beolvasott, gyorsítótárazott beállítások."""
    return Settings()
