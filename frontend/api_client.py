"""HTTP-kliens a saját FastAPI-backendhez (időkorláttal és hibakezeléssel)."""

from __future__ import annotations

import logging
from typing import Any

import requests

logger = logging.getLogger("frontend.api")


class ApiError(Exception):
    """A backend hívása sikertelen; az üzenet a felhasználónak szól."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ApiClient:
    """A Közös Kassza API vékony kliense."""

    def __init__(self, base_url: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        try:
            resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
        except requests.Timeout as exc:
            logger.warning("Időtúllépés: %s %s", method, path)
            raise ApiError("A backend nem válaszolt időben. (Az ingyenes Render-szolgáltatás "
                           "inaktivitás után kb. 1 perc alatt ébred fel – próbáld újra.)") from exc
        except requests.ConnectionError as exc:
            logger.warning("Kapcsolódási hiba: %s %s", method, path)
            raise ApiError("A backend nem érhető el.") from exc

        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail")
            except ValueError:
                detail = None
            if isinstance(detail, list):  # FastAPI validációs hibalista
                detail = "; ".join(
                    f"{'.'.join(str(p) for p in d.get('loc', [])[1:])}: {d.get('msg')}"
                    for d in detail
                )
            logger.info("API-hiba %s: %s %s", resp.status_code, method, path)
            raise ApiError(detail or f"Hiba ({resp.status_code})", resp.status_code)
        return resp.json()

    # --- végpontok ---------------------------------------------------------
    def health(self) -> dict:
        return self._request("GET", "/health")

    def list_groups(self) -> list[dict]:
        return self._request("GET", "/groups")

    def create_group(self, name: str, members: list[str]) -> dict:
        return self._request("POST", "/groups", json={"name": name, "members": members})

    def add_member(self, group_id: int, name: str) -> dict:
        return self._request("POST", f"/groups/{group_id}/members", json={"name": name})

    def list_expenses(self, group_id: int, category: str | None = None) -> list[dict]:
        params = {"category": category} if category else None
        return self._request("GET", f"/groups/{group_id}/expenses", params=params)

    def add_expense(self, group_id: int, payload: dict) -> dict:
        return self._request("POST", f"/groups/{group_id}/expenses", json=payload)

    def balances(self, group_id: int) -> list[dict]:
        return self._request("GET", f"/groups/{group_id}/balances")

    def settlement(self, group_id: int) -> list[dict]:
        return self._request("GET", f"/groups/{group_id}/settlement")

    def stats(self, group_id: int) -> dict:
        return self._request("GET", f"/groups/{group_id}/stats")
