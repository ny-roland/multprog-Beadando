"""A karbantartó vezérlő beállításai (környezeti változók / .env)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class MaintenanceConfig(BaseSettings):
    """Minden szolgáltatói azonosító és korlát konfigurálható, nincs a kódba égetve."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Render API és erőforrások
    render_api_key: str = ""
    render_api_base: str = "https://api.render.com/v1"
    render_owner_id: str = ""
    render_backend_service_id: str = ""
    render_postgres_id: str = ""  # a kezdeti (kijelölt) példány; csere után az állapotfájl veszi át
    backend_public_url: str = ""
    admin_token: str = ""

    # az új példány kifejezett paraméterei
    new_db_plan: str = "free"
    new_db_region: str = "frankfurt"
    new_db_version: str = "16"
    new_db_name_prefix: str = "raktar-db"
    database_name: str = "raktar"
    database_user: str = "raktar"
    # külső elérés az új példányhoz (vesszővel elválasztott CIDR-lista); a vezérlő gépének
    # címe kell, hogy a mentés visszatölthető legyen. Pl. "84.1.2.3/32" vagy "0.0.0.0/0"
    new_db_ip_allowlist: str = "0.0.0.0/0"

    # időzítés és döntés
    check_interval_seconds: int = 300
    expiry_threshold_days: int = 5
    planned_maintenance_at: datetime | None = None
    maintenance_request_id: str = ""

    # engedélyek az ütemezett (automatikus) cseréhez – üresen hagyva nincs automatikus csere
    swap_approved_source_id: str = ""
    delete_approved_source_id: str = ""

    # helyi, a forrástól és a backendtől független tárolás
    backup_dir: Path = Path("backups")
    state_dir: Path = Path("maintenance_state")
    local_verify_database_url: str = ""

    # hálózat
    http_timeout_seconds: float = 20.0
    max_retries: int = 4
    retry_base_delay_seconds: float = 2.0
    wait_timeout_seconds: int = 1500
    poll_interval_seconds: float = 10.0

    @field_validator("planned_maintenance_at")
    @classmethod
    def _require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("A PLANNED_MAINTENANCE_AT értékét időzónával kell megadni (pl. ...Z).")
        return value

    def missing_for_cloud(self) -> list[str]:
        """A felhős műveletekhez hiányzó beállítások nevei."""
        required = {
            "RENDER_API_KEY": self.render_api_key,
            "RENDER_OWNER_ID": self.render_owner_id,
            "RENDER_BACKEND_SERVICE_ID": self.render_backend_service_id,
            "BACKEND_PUBLIC_URL": self.backend_public_url,
            "ADMIN_TOKEN": self.admin_token,
        }
        return [name for name, value in required.items() if not value]
