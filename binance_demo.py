"""
High-level Binance Demo Trading operations.

Wraps DemoBinanceClient with convenience methods for spot, futures,
wallet, and margin operations on the Binance testnet.

Environment variables:
    BINANCE_DEMO_API_KEY   — API key for the demo account
    BINANCE_DEMO_SECRET    — API secret for the demo account
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from binance_client import (
    FUTURES_BASE_URL,
    SPOT_BASE_URL,
    BinanceAPIError,
    DemoBinanceClient,
)

logger = logging.getLogger(__name__)


# ── Pydantic models ──────────────────────────────────────────────────────


class OrderResponse(BaseModel):
    """Normalized order response for both spot and futures."""

    symbol: str = ""
    order_id: int = 0
    client_order_id: str = ""
    transact_time: int = 0
    price: str = "0"
    orig_qty: str = "0"
    executed_qty: str = "0"
    status: str = ""
    type: str = ""
    side: str = ""
    market: str = "spot"


class BalanceInfo(BaseModel):
    """Single asset balance."""

    asset: str = ""
    free: str = "0"
    locked: str = "0"


class AccountSnapshot(BaseModel):
    """Account balance snapshot."""

    balances: list[BalanceInfo] = Field(default_factory=list)
    can_trade: bool = False
    can_withdraw: bool = False
    can_deposit: bool = False


class Market(StrEnum):
    SPOT = "spot"
    FUTURES = "futures"


# ── Demo Trading ─────────────────────────────────────────────────────────


class DemoTrading:
    """High-level Binance Demo Trading interface.

    Manages spot and futures clients with env-var auth.
    """

    def __init__(
        self,
        spot_client: DemoBinanceClient,
        futures_client: DemoBinanceClient,
    ):
        self._spot = spot_client
        self._futures = futures_client

    @classmethod
    def from_env(cls) -> DemoTrading:
        """Create from BINANCE_DEMO_API_KEY / BINANCE_DEMO_SECRET env vars."""
        spot = DemoBinanceClient.from_env(base_url=SPOT_BASE_URL)
        futures = DemoBinanceClient.from_env(base_url=FUTURES_BASE_URL)
        return cls(spot_client=spot, futures_client=futures)

    def _client(self, market: Market = Market.SPOT) -> DemoBinanceClient:
        return self._spot if market == Market.SPOT else self._futures

    # ── Account ──────────────────────────────────────────────────────

    async def account_info(self, market: Market = Market.SPOT) -> dict[str, Any]:
        """Get account information."""
        if market == Market.SPOT:
            return await self._spot.get("/api/v3/account")
        return await self._futures.get("/fapi/v2/account")

    async def balances(self, market: Market = Market.SPOT) -> list[dict[str, Any]]:
        """Get asset balances."""
        info = await self.account_info(market)
        if market == Market.SPOT:
            return info.get("balances", [])
        # Futures returns balances differently
        return info.get("assets", [])

    async def account_snapshot(self, snapshot_type: str = "SPOT") -> dict[str, Any]:
        """Get daily account snapshot (spot only)."""
        return await self._spot.get(
            "/sapi/v1/accountSnapshot", params={"type": snapshot_type}
        )

    # ── Market Data ──────────────────────────────────────────────────

    async def market_price(
        self, symbol: str, market: Market = Market.SPOT
    ) -> dict[str, Any]:
        """Get current price for a symbol."""
        client = self._client(market)
        if market == Market.SPOT:
            return await client.get(
                "/api/v3/ticker/price", params={"symbol": symbol}, signed=False
            )
        return await client.get(
            "/fapi/v1/ticker/price", params={"symbol": symbol}, signed=False
        )

    async def order_book(
        self, symbol: str, limit: int = 10, market: Market = Market.SPOT
    ) -> dict[str, Any]:
        """Get order book depth."""
        client = self._client(market)
        path = "/api/v3/depth" if market == Market.SPOT else "/fapi/v1/depth"
        return await client.get(
            path, params={"symbol": symbol, "limit": limit}, signed=False
        )

    async def klines(
        self,
        symbol: str,
        interval: str = "1h",
        limit: int = 100,
        market: Market = Market.SPOT,
    ) -> list[list[Any]]:
        """Get kline/candlestick data."""
        client = self._client(market)
        path = "/api/v3/klines" if market == Market.SPOT else "/fapi/v1/klines"
        result = await client.get(
            path,
            params={"symbol": symbol, "interval": interval, "limit": limit},
            signed=False,
        )
        return result if isinstance(result, list) else []

    async def exchange_info(self, market: Market = Market.SPOT) -> dict[str, Any]:
        """Get exchange trading rules and symbol information."""
        client = self._client(market)
        if market == Market.SPOT:
            return await client.get("/api/v3/exchangeInfo", signed=False)
        return await client.get("/fapi/v1/exchangeInfo", signed=False)

    # ── Spot Trading ─────────────────────────────────────────────────

    async def spot_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float | None = None,
        price: float | None = None,
        time_in_force: str | None = None,
        quote_order_qty: float | None = None,
        new_client_order_id: str | None = None,
        stop_price: float | None = None,
    ) -> dict[str, Any]:
        """Place a spot order on the testnet."""
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side.upper(),
            "type": order_type.upper(),
        }
        if quantity is not None:
            params["quantity"] = quantity
        if price is not None:
            params["price"] = price
        if time_in_force:
            params["timeInForce"] = time_in_force
        if quote_order_qty is not None:
            params["quoteOrderQty"] = quote_order_qty
        if new_client_order_id:
            params["newClientOrderId"] = new_client_order_id
        if stop_price is not None:
            params["stopPrice"] = stop_price

        return await self._spot.post("/api/v3/order", params=params)

    # ── Futures Trading ──────────────────────────────────────────────

    async def futures_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float | None = None,
        price: float | None = None,
        time_in_force: str | None = None,
        position_side: str | None = None,
        reduce_only: bool | None = None,
        new_client_order_id: str | None = None,
        stop_price: float | None = None,
        close_position: bool | None = None,
        activation_price: float | None = None,
        callback_rate: float | None = None,
        working_type: str | None = None,
    ) -> dict[str, Any]:
        """Place a futures order on the testnet."""
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side.upper(),
            "type": order_type.upper(),
        }
        if quantity is not None:
            params["quantity"] = quantity
        if price is not None:
            params["price"] = price
        if time_in_force:
            params["timeInForce"] = time_in_force
        if position_side:
            params["positionSide"] = position_side.upper()
        if reduce_only is not None:
            params["reduceOnly"] = "true" if reduce_only else "false"
        if new_client_order_id:
            params["newClientOrderId"] = new_client_order_id
        if stop_price is not None:
            params["stopPrice"] = stop_price
        if close_position is not None:
            params["closePosition"] = "true" if close_position else "false"
        if activation_price is not None:
            params["activationPrice"] = activation_price
        if callback_rate is not None:
            params["callbackRate"] = callback_rate
        if working_type:
            params["workingType"] = working_type

        return await self._futures.post("/fapi/v1/order", params=params)

    # ── Order Management ─────────────────────────────────────────────

    async def get_order(
        self,
        symbol: str,
        order_id: int,
        market: Market = Market.SPOT,
    ) -> dict[str, Any]:
        """Query an order by symbol and order ID."""
        client = self._client(market)
        path = "/api/v3/order" if market == Market.SPOT else "/fapi/v1/order"
        return await client.get(path, params={"symbol": symbol, "orderId": order_id})

    async def cancel_order(
        self,
        symbol: str,
        order_id: int,
        market: Market = Market.SPOT,
    ) -> dict[str, Any]:
        """Cancel an active order."""
        client = self._client(market)
        path = "/api/v3/order" if market == Market.SPOT else "/fapi/v1/order"
        return await client.delete(path, params={"symbol": symbol, "orderId": order_id})

    async def open_orders(
        self,
        symbol: str | None = None,
        market: Market = Market.SPOT,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        """Get all open orders, optionally filtered by symbol."""
        client = self._client(market)
        path = "/api/v3/openOrders" if market == Market.SPOT else "/fapi/v1/openOrders"
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = symbol
        return await client.get(path, params=params)

    # ── Futures Positions ────────────────────────────────────────────

    async def positions(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """Get futures position information."""
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = symbol
        result = await self._futures.get("/fapi/v2/positionRisk", params=params)
        return result if isinstance(result, list) else []

    async def change_leverage(self, symbol: str, leverage: int) -> dict[str, Any]:
        """Change initial leverage for a futures symbol."""
        return await self._futures.post(
            "/fapi/v1/leverage",
            params={"symbol": symbol, "leverage": leverage},
        )

    async def change_margin_type(self, symbol: str, margin_type: str) -> dict[str, Any]:
        """Change margin type (ISOLATED or CROSSED) for a futures symbol."""
        return await self._futures.post(
            "/fapi/v1/marginType",
            params={"symbol": symbol, "marginType": margin_type.upper()},
        )

    # ── Trade History ────────────────────────────────────────────────

    async def trade_history(
        self,
        symbol: str,
        market: Market = Market.SPOT,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Get account trade list for a symbol."""
        client = self._client(market)
        if market == Market.SPOT:
            path = "/api/v3/myTrades"
        else:
            path = "/fapi/v1/userTrades"
        result = await client.get(path, params={"symbol": symbol, "limit": limit})
        return result if isinstance(result, list) else []

    # ── Wallet ───────────────────────────────────────────────────────

    async def transfer(
        self,
        asset: str,
        amount: float,
        from_type: str,
        to_type: str,
    ) -> dict[str, Any]:
        """Execute a universal transfer between wallets."""
        return await self._spot.post(
            "/sapi/v1/asset/transfer",
            params={
                "asset": asset,
                "amount": amount,
                "type": f"{from_type}_{to_type}",
            },
        )

    # ── Connectivity ─────────────────────────────────────────────────

    async def ping(self, market: Market = Market.SPOT) -> dict[str, Any]:
        """Test connectivity."""
        client = self._client(market)
        if market == Market.SPOT:
            return await client.get("/api/v3/ping", signed=False)
        return await client.get("/fapi/v1/ping", signed=False)

    async def server_time(self, market: Market = Market.SPOT) -> dict[str, Any]:
        """Get server time."""
        client = self._client(market)
        if market == Market.SPOT:
            return await client.get("/api/v3/time", signed=False)
        return await client.get("/fapi/v1/time", signed=False)

    # ── Lifecycle ────────────────────────────────────────────────────

    async def close(self) -> None:
        """Close underlying HTTP clients."""
        await self._spot.close()
        await self._futures.close()

    async def __aenter__(self) -> DemoTrading:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()


def create_demo_client(
    api_key: str | None = None,
    api_secret: str | None = None,
) -> DemoTrading:
    """Factory function to create a DemoTrading instance.

    Falls back to BINANCE_DEMO_API_KEY / BINANCE_DEMO_SECRET env vars.
    """
    import os

    key = api_key or os.environ.get("BINANCE_DEMO_API_KEY", "")
    secret = api_secret or os.environ.get("BINANCE_DEMO_SECRET", "")
    if not key or not secret:
        raise BinanceAPIError(
            0, -1, "API key and secret required (args or BINANCE_DEMO_* env vars)"
        )
    spot = DemoBinanceClient(api_key=key, api_secret=secret, base_url=SPOT_BASE_URL)
    futures = DemoBinanceClient(
        api_key=key, api_secret=secret, base_url=FUTURES_BASE_URL
    )
    return DemoTrading(spot_client=spot, futures_client=futures)
