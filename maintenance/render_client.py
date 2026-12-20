"""Aszinkron Render API-kliens időkorláttal és korlátozott újrapróbálkozással."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

import httpx

from maintenance.decisions import is_retryable, retry_delay

logger = logging.getLogger("maintenance.render")

RENDER_API = "https://api.render.com/v1"


class RenderApiError(Exception):
    """Sikertelen Render API-hívás."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status

    @property
    def retryable(self) -> bool:
        return is_retryable(self.status)

    @property
    def uncertain(self) -> bool:
        """Nem tudni, végrehajtódott-e (időtúllépés vagy szerverhiba)."""
        return self.status is None or self.status >= 500


class RenderClient:
    """A Render REST API-jának a cseréhez szükséges műveletei.

    Átmeneti hibánál (hálózat, 429, 5xx) legfeljebb ``max_attempts``-szor
    próbálkozik; jogosultsági és kvótahiba (401/402/403) azonnal hibát ad,
    és soha nem vált automatikusan fizetős csomagra.
    """

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = RENDER_API,
        timeout: float = 20.0,
        max_attempts: int = 4,
        base_delay: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self._sleep = sleep

    async def __aenter__(self) -> RenderClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _request(
        self, method: str, path: str, *, retry: bool = True, **kwargs: Any
    ) -> httpx.Response:
        attempts = self.max_attempts if retry else 1
        for attempt in range(1, attempts + 1):
            try:
                resp = await self._client.request(method, path, **kwargs)
            except httpx.TransportError as exc:  # időtúllépés is ide tartozik
                logger.warning("Hálózati hiba (%s %s), %d. próba: %s",
                               method, path, attempt, exc.__class__.__name__)
                if attempt == attempts:
                    raise RenderApiError(f"Hálózati hiba: {exc.__class__.__name__}") from exc
                await self._sleep(retry_delay(attempt, self.base_delay))
                continue
            if resp.status_code < 400:
                return resp
            message = self._error_message(resp)
            if is_retryable(resp.status_code) and attempt < attempts:
                delay = retry_delay(attempt, self.base_delay, resp.headers.get("Retry-After"))
                logger.warning("Átmeneti hiba %s (%s %s), újra %.1f s múlva",
                               resp.status_code, method, path, delay)
                await self._sleep(delay)
                continue
            raise RenderApiError(f"{method} {path} → {resp.status_code}: {message}",
                                 resp.status_code)
        raise RenderApiError("Elfogytak a próbálkozások")  # pragma: no cover

    @staticmethod
    def _error_message(resp: httpx.Response) -> str:
        try:
            return str(resp.json().get("message", resp.text))[:200]
        except ValueError:
            return resp.text[:200]

    # --- munkaterület ------------------------------------------------------------
    async def list_owners(self) -> list[dict]:
        resp = await self._request("GET", "/owners", params={"limit": 100})
        return [item["owner"] for item in resp.json()]

    # --- Postgres ---------------------------------------------------------------------
    async def get_postgres(self, postgres_id: str) -> dict:
        return (await self._request("GET", f"/postgres/{postgres_id}")).json()

    async def list_postgres(self, *, name: str | None = None,
                            owner_id: str | None = None) -> list[dict]:
        params: dict[str, Any] = {"limit": 100, "includeReplicas": "false"}
        if name:
            params["name"] = name
        if owner_id:
            params["ownerId"] = owner_id
        resp = await self._request("GET", "/postgres", params=params)
        return [item["postgres"] for item in resp.json()]

    async def create_postgres(self, body: dict) -> dict:
        # Nem ismételjük automatikusan: időtúllépés után előbb egyeztetni kell.
        return (await self._request("POST", "/postgres", json=body, retry=False)).json()

    async def delete_postgres(self, postgres_id: str) -> None:
        await self._request("DELETE", f"/postgres/{postgres_id}")

    async def connection_info(self, postgres_id: str) -> dict:
        return (await self._request("GET", f"/postgres/{postgres_id}/connection-info")).json()

    # --- webszolgáltatás ------------------------------------------------------------
    async def get_service(self, service_id: str) -> dict:
        return (await self._request("GET", f"/services/{service_id}")).json()

    async def set_env_var(self, service_id: str, key: str, value: str) -> None:
        """Egyetlen környezeti változó beállítása; a többi változatlan marad."""
        await self._request("PUT", f"/services/{service_id}/env-vars/{key}",
                            json={"value": value})

    async def trigger_deploy(self, service_id: str) -> dict:
        resp = await self._request("POST", f"/services/{service_id}/deploys",
                                   json={"clearCache": "do_not_clear"})
        return resp.json() if resp.content else {}

    async def get_deploy(self, service_id: str, deploy_id: str) -> dict:
        return (await self._request("GET", f"/services/{service_id}/deploys/{deploy_id}")).json()

    async def list_deploys(self, service_id: str, limit: int = 1) -> list[dict]:
        resp = await self._request("GET", f"/services/{service_id}/deploys",
                                   params={"limit": limit})
        return [item["deploy"] for item in resp.json()]


async def wait_until(
    check: Callable[[], Awaitable[bool]],
    *,
    timeout: float,
    interval: float = 10.0,
    what: str = "állapot",
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Időkorlátos állapotvárakozás: ``check()`` igazra váltásáig vagy időtúllépésig."""
    deadline = time.monotonic() + timeout
    while True:
        if await check():
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Időtúllépés várakozás közben: {what}")
        logger.info("Várakozás: %s …", what)
        await sleep(interval)
