"""A saját FastAPI-backend hívása időkorláttal és érthető hibaüzenetekkel."""
from __future__ import annotations

import logging
from typing import Any

import requests

logger = logging.getLogger("frontend.api")


class ApiError(Exception):
    """A felhasználónak megjeleníthető hiba."""


class ApiClient:
    """Vékony kliens a backend végpontjaihoz."""

    def __init__(self, base_url: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        try:
            response = self.session.request(method, url, timeout=self.timeout, **kwargs)
        except requests.Timeout as exc:
            logger.warning("Időtúllépés: %s %s", method, path)
            raise ApiError("A backend nem válaszolt időben. Az ingyenes szerver ébredése "
                           "akár egy percig is tarthat – próbáld újra.") from exc
        except requests.ConnectionError as exc:
            logger.warning("Kapcsolódási hiba: %s %s", method, path)
            raise ApiError("Nem sikerült kapcsolódni a backendhez.") from exc
        if response.status_code >= 400:
            raise ApiError(self._error_message(response))
        return response.json()

    @staticmethod
    def _error_message(response: requests.Response) -> str:
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = None
        if isinstance(detail, list):  # FastAPI validációs hibák
            detail = "; ".join(f"{'/'.join(map(str, d.get('loc', [])[1:]))}: {d.get('msg')}" for d in detail)
        return f"Hiba ({response.status_code}): {detail or response.reason}"

    def list_products(self, category: str | None = None, low_stock: bool = False) -> list[dict]:
        params: dict[str, Any] = {"low_stock": low_stock}
        if category:
            params["category"] = category
        return self._request("GET", "/products", params=params)

    def get_product(self, product_id: int) -> dict:
        return self._request("GET", f"/products/{product_id}")

    def create_product(self, data: dict) -> dict:
        return self._request("POST", "/products", json=data)

    def add_movement(self, product_id: int, data: dict) -> dict:
        return self._request("POST", f"/products/{product_id}/movements", json=data)

    def reorder_suggestions(self, window_days: int, coverage_days: int) -> dict:
        return self._request("GET", "/reorder-suggestions",
                             params={"window_days": window_days, "coverage_days": coverage_days})

    def category_stats(self) -> list[dict]:
        return self._request("GET", "/stats/categories")
