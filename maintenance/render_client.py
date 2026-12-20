"""Aszinkron Render API kliens korlátozott újrapróbálkozással."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx

logger = logging.getLogger("maintenance.render")
T = TypeVar("T")


class ProviderError(Exception):
    """Szolgáltatói hiba."""


class TransientProviderError(ProviderError):
    """Átmeneti hiba (időtúllépés, hálózat, 429, 5xx) – újrapróbálható."""


class PermanentProviderError(ProviderError):
    """Nem újrapróbálható hiba (jogosultság, kvóta, hibás kérés)."""


class ResourceNotFound(ProviderError):
    """A kért erőforrás nem létezik (404)."""


async def with_retries(
    operation: Callable[[], Awaitable[T]],
    attempts: int = 4,
    base_delay: float = 2.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    description: str = "API-hívás",
) -> T:
    """Átmeneti hibánál legfeljebb ``attempts`` próbálkozás exponenciális várakozással.

    Jogosultsági, kvóta- és 404-es hibát nem ismétel: ezek azonnal továbbmennek,
    így kvótahiba sem vezethet automatikus csomagváltáshoz.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await operation()
        except TransientProviderError as exc:
            if attempt == attempts:
                logger.error("%s: %d próbálkozás után sem sikerült (%s)", description, attempts, exc)
                raise
            delay = base_delay * 2 ** (attempt - 1)
            logger.warning("%s: átmeneti hiba (%s), újra %.1f mp múlva [%d/%d]",
                           description, exc, delay, attempt, attempts)
            await sleep(delay)
    raise AssertionError("elérhetetlen")


def _unwrap_list(payload: Any, key: str) -> list[dict]:
    """A Render listaválaszai ``[{"cursor": ..., "<key>": {...}}]`` alakúak."""
    items = payload if isinstance(payload, list) else payload.get("items", [])
    return [item.get(key, item) if isinstance(item, dict) else item for item in items]


class RenderClient:
    """A szükséges Render API-műveletek vékony, aszinkron burkolója."""

    def __init__(self, api_key: str, base_url: str = "https://api.render.com/v1",
                 timeout: float = 20.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            transport=transport,
        )

    async def __aenter__(self) -> RenderClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = await self._client.request(method, path, **kwargs)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise TransientProviderError(f"{method} {path}: {type(exc).__name__}") from exc
        if response.status_code == 404:
            raise ResourceNotFound(f"{method} {path}: 404")
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientProviderError(f"{method} {path}: HTTP {response.status_code}")
        if response.status_code >= 400:
            # a válasz törzse nem tartalmaz titkot, de röviden tartjuk
            raise PermanentProviderError(
                f"{method} {path}: HTTP {response.status_code} {response.text[:200]}"
            )
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    # --- munkaterület és szolgáltatás --------------------------------------------
    async def get_owner(self, owner_id: str) -> dict:
        return await self._request("GET", f"/owners/{owner_id}")

    async def get_service(self, service_id: str) -> dict:
        return await self._request("GET", f"/services/{service_id}")

    async def list_env_var_keys(self, service_id: str) -> list[str]:
        """Csak a kulcsneveket adja vissza, az értékeket nem (titkok)."""
        payload = await self._request("GET", f"/services/{service_id}/env-vars", params={"limit": 100})
        return [item.get("key", "") for item in _unwrap_list(payload, "envVar")]

    async def update_env_var(self, service_id: str, key: str, value: str) -> None:
        """Egyetlen környezeti változó frissítése; a többi beállítás változatlan marad."""
        await self._request("PUT", f"/services/{service_id}/env-vars/{key}", json={"value": value})

    async def trigger_deploy(self, service_id: str) -> str:
        payload = await self._request("POST", f"/services/{service_id}/deploys",
                                      json={"clearCache": "do_not_clear"})
        return payload["id"]

    async def get_deploy(self, service_id: str, deploy_id: str) -> dict:
        return await self._request("GET", f"/services/{service_id}/deploys/{deploy_id}")

    # --- Postgres ----------------------------------------------------------------
    async def get_postgres(self, postgres_id: str) -> dict:
        return await self._request("GET", f"/postgres/{postgres_id}")

    async def list_postgres(self, owner_id: str, name: str | None = None) -> list[dict]:
        params: dict[str, Any] = {"ownerId": owner_id, "limit": 100}
        if name:
            params["name"] = name
        payload = await self._request("GET", "/postgres", params=params)
        return _unwrap_list(payload, "postgres")

    async def create_postgres(self, *, name: str, owner_id: str, plan: str, region: str,
                              version: str, database_name: str, database_user: str,
                              ip_allow_list: list[str] | None = None) -> dict:
        body = {
            "name": name,
            "ownerId": owner_id,
            "plan": plan,
            "region": region,
            "version": version,
            "databaseName": database_name,
            "databaseUser": database_user,
        }
        if ip_allow_list:
            body["ipAllowList"] = [{"cidrBlock": c, "description": "karbantarto"} for c in ip_allow_list]
        return await self._request("POST", "/postgres", json=body)

    async def get_connection_info(self, postgres_id: str) -> dict:
        """Kapcsolati adatok – titkot tartalmaz, soha nem naplózzuk és nem mentjük."""
        return await self._request("GET", f"/postgres/{postgres_id}/connection-info")

    async def delete_postgres(self, postgres_id: str) -> None:
        await self._request("DELETE", f"/postgres/{postgres_id}")
