"""
Low-level authenticated HTTP client for the Binance Demo/Testnet API.

Handles HMAC-SHA256 request signing, retry with backoff on 429s,
and both spot and futures testnet endpoints.

Environment variables:
    BINANCE_DEMO_API_KEY   — API key for the demo account
    BINANCE_DEMO_SECRET    — API secret for the demo account
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

SPOT_BASE_URL = "https://testnet.binance.vision"
FUTURES_BASE_URL = "https://testnet.binancefuture.com"

DEFAULT_RECV_WINDOW = 5000
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0  # seconds


class BinanceAPIError(Exception):
    """Raised when the Binance API returns an error response."""

    def __init__(self, status_code: int, code: int, msg: str):
        self.status_code = status_code
        self.code = code
        self.msg = msg
        super().__init__(f"Binance API error {code}: {msg} (HTTP {status_code})")


class DemoBinanceClient:
    """Authenticated HTTP client for Binance Demo/Testnet API.

    Handles HMAC-SHA256 signing, automatic timestamp injection,
    and retry with exponential backoff on rate-limit (429) responses.
    """

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str = SPOT_BASE_URL,
        recv_window: int = DEFAULT_RECV_WINDOW,
        timeout: float = 30.0,
    ):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = base_url.rstrip("/")
        self.recv_window = recv_window
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            headers=self._get_headers(),
        )

    @classmethod
    def from_env(cls, base_url: str = SPOT_BASE_URL) -> DemoBinanceClient:
        """Create client from BINANCE_DEMO_API_KEY / BINANCE_DEMO_SECRET env vars."""
        api_key = os.environ.get("BINANCE_DEMO_API_KEY", "")
        api_secret = os.environ.get("BINANCE_DEMO_SECRET", "")
        if not api_key or not api_secret:
            raise BinanceAPIError(
                0, -1, "BINANCE_DEMO_API_KEY and BINANCE_DEMO_SECRET must be set"
            )
        return cls(api_key=api_key, api_secret=api_secret, base_url=base_url)

    # ── Signing ──────────────────────────────────────────────────────────

    def _get_headers(self) -> dict[str, str]:
        return {"X-MBX-APIKEY": self.api_key}

    def _sign_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Add timestamp + recvWindow, then HMAC-SHA256 sign the query string."""
        signed = dict(params)
        signed["timestamp"] = int(time.time() * 1000)
        signed["recvWindow"] = self.recv_window

        query_string = "&".join(f"{k}={v}" for k, v in sorted(signed.items()))
        signature = hmac.new(
            self.api_secret.encode(), query_string.encode(), hashlib.sha256
        ).hexdigest()
        signed["signature"] = signature
        return signed

    # ── Generic request with retry ───────────────────────────────────────

    async def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        signed: bool = True,
    ) -> Any:
        """Send an HTTP request with optional signing and retry on 429."""
        params = dict(params) if params else {}

        if signed:
            params = self._sign_params(params)

        for attempt in range(MAX_RETRIES + 1):
            response = await self._client.request(method, path, params=params)

            if response.status_code == 429 and attempt < MAX_RETRIES:
                delay = RETRY_BASE_DELAY * (2**attempt)
                retry_after = response.headers.get("Retry-After")
                if retry_after:
                    delay = max(delay, float(retry_after))
                logger.warning(
                    "Rate limited on %s %s, retrying in %.1fs (attempt %d)",
                    method,
                    path,
                    delay,
                    attempt + 1,
                )
                await asyncio.sleep(delay)
                continue

            if response.status_code >= 400:
                try:
                    err = response.json()
                    raise BinanceAPIError(
                        response.status_code,
                        err.get("code", -1),
                        err.get("msg", response.text),
                    )
                except ValueError:
                    raise BinanceAPIError(response.status_code, -1, response.text)

            return response.json()

    async def get(
        self, path: str, params: dict[str, Any] | None = None, signed: bool = True
    ) -> Any:
        return await self.request("GET", path, params=params, signed=signed)

    async def post(
        self, path: str, params: dict[str, Any] | None = None, signed: bool = True
    ) -> Any:
        return await self.request("POST", path, params=params, signed=signed)

    async def put(
        self, path: str, params: dict[str, Any] | None = None, signed: bool = True
    ) -> Any:
        return await self.request("PUT", path, params=params, signed=signed)

    async def delete(
        self, path: str, params: dict[str, Any] | None = None, signed: bool = True
    ) -> Any:
        return await self.request("DELETE", path, params=params, signed=signed)

    # ── Connectivity helpers ─────────────────────────────────────────────

    async def ping(self) -> dict[str, Any]:
        """Test connectivity to the API."""
        return await self.get("/api/v3/ping", signed=False)

    async def server_time(self) -> dict[str, Any]:
        """Get server time."""
        return await self.get("/api/v3/time", signed=False)

    async def exchange_info(self, symbol: str | None = None) -> dict[str, Any]:
        """Get exchange info, optionally filtered by symbol."""
        params = {}
        if symbol:
            params["symbol"] = symbol
        return await self.get("/api/v3/exchangeInfo", params=params, signed=False)

    # ── Lifecycle ────────────────────────────────────────────────────────

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> DemoBinanceClient:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()
