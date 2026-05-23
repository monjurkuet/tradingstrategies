"""Unit tests for binance_demo.py — DemoTrading with mocked clients."""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from binance_demo import (
    DemoTrading,
    Market,
    OrderResponse,
    BalanceInfo,
    create_demo_client,
)
from binance_client import BinanceAPIError, DemoBinanceClient


# ── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture
def mock_spot():
    client = MagicMock(spec=DemoBinanceClient)
    client.get = AsyncMock(return_value={})
    client.post = AsyncMock(return_value={})
    client.delete = AsyncMock(return_value={})
    client.close = AsyncMock()
    return client


@pytest.fixture
def mock_futures():
    client = MagicMock(spec=DemoBinanceClient)
    client.get = AsyncMock(return_value={})
    client.post = AsyncMock(return_value={})
    client.delete = AsyncMock(return_value={})
    client.close = AsyncMock()
    return client


@pytest.fixture
def demo(mock_spot, mock_futures):
    return DemoTrading(spot_client=mock_spot, futures_client=mock_futures)


# ── from_env ──────────────────────────────────────────────────────────────


def test_from_env():
    with patch.dict(
        os.environ, {"BINANCE_DEMO_API_KEY": "k", "BINANCE_DEMO_SECRET": "s"}
    ):
        with patch("binance_demo.DemoBinanceClient") as MockClient:
            MockClient.from_env.return_value = MagicMock()
            DemoTrading.from_env()
            assert MockClient.from_env.call_count == 2


# ── Market routing ────────────────────────────────────────────────────────


def test_client_routing_spot(demo, mock_spot):
    assert demo._client(Market.SPOT) is mock_spot


def test_client_routing_futures(demo, mock_futures):
    assert demo._client(Market.FUTURES) is mock_futures


# ── Account ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_account_info_spot(demo, mock_spot):
    mock_spot.get.return_value = {"balances": [{"asset": "USDT", "free": "10000"}]}
    result = await demo.account_info(Market.SPOT)
    mock_spot.get.assert_called_once_with("/api/v3/account")
    assert "balances" in result


@pytest.mark.asyncio
async def test_account_info_futures(demo, mock_futures):
    mock_futures.get.return_value = {"assets": []}
    await demo.account_info(Market.FUTURES)
    mock_futures.get.assert_called_once_with("/fapi/v2/account")


@pytest.mark.asyncio
async def test_balances_spot(demo, mock_spot):
    mock_spot.get.return_value = {
        "balances": [{"asset": "BTC", "free": "1.0", "locked": "0"}]
    }
    result = await demo.balances(Market.SPOT)
    assert len(result) == 1
    assert result[0]["asset"] == "BTC"


# ── Market Data ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_market_price_spot(demo, mock_spot):
    mock_spot.get.return_value = {"symbol": "BTCUSDT", "price": "42000.00"}
    result = await demo.market_price("BTCUSDT", Market.SPOT)
    assert result["price"] == "42000.00"
    mock_spot.get.assert_called_once()


@pytest.mark.asyncio
async def test_market_price_futures(demo, mock_futures):
    mock_futures.get.return_value = {"symbol": "BTCUSDT", "price": "42000.00"}
    result = await demo.market_price("BTCUSDT", Market.FUTURES)
    assert result["price"] == "42000.00"


@pytest.mark.asyncio
async def test_order_book(demo, mock_spot):
    mock_spot.get.return_value = {"bids": [["42000", "1"]], "asks": [["42001", "0.5"]]}
    result = await demo.order_book("BTCUSDT", limit=5)
    assert "bids" in result


@pytest.mark.asyncio
async def test_klines(demo, mock_spot):
    mock_spot.get.return_value = [[0, "42000", "42100", "41900", "42050", "100"]]
    result = await demo.klines("BTCUSDT", interval="1h", limit=1)
    assert len(result) == 1


@pytest.mark.asyncio
async def test_klines_non_list(demo, mock_spot):
    mock_spot.get.return_value = {"error": "not a list"}
    result = await demo.klines("BTCUSDT")
    assert result == []


# ── Spot Order ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_spot_order_market(demo, mock_spot):
    mock_spot.post.return_value = {"orderId": 1, "status": "NEW"}
    await demo.spot_order(
        symbol="BTCUSDT", side="BUY", order_type="MARKET", quantity=0.001
    )
    mock_spot.post.assert_called_once()
    call_args = mock_spot.post.call_args
    assert call_args[0][0] == "/api/v3/order"
    params = call_args[1]["params"]
    assert params["symbol"] == "BTCUSDT"
    assert params["side"] == "BUY"
    assert params["type"] == "MARKET"


@pytest.mark.asyncio
async def test_spot_order_limit(demo, mock_spot):
    mock_spot.post.return_value = {"orderId": 2, "status": "NEW"}
    await demo.spot_order(
        symbol="ETHUSDT",
        side="SELL",
        order_type="LIMIT",
        quantity=0.1,
        price=3000,
        time_in_force="GTC",
    )
    params = mock_spot.post.call_args[1]["params"]
    assert params["price"] == 3000
    assert params["timeInForce"] == "GTC"


# ── Futures Order ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_futures_order(demo, mock_futures):
    mock_futures.post.return_value = {"orderId": 10, "status": "NEW"}
    await demo.futures_order(
        symbol="BTCUSDT",
        side="BUY",
        order_type="LIMIT",
        quantity=0.01,
        price=40000,
        time_in_force="GTC",
    )
    mock_futures.post.assert_called_once()
    params = mock_futures.post.call_args[1]["params"]
    assert params["symbol"] == "BTCUSDT"
    assert params["side"] == "BUY"


@pytest.mark.asyncio
async def test_futures_order_with_position_side(demo, mock_futures):
    mock_futures.post.return_value = {"orderId": 11}
    await demo.futures_order(
        symbol="BTCUSDT",
        side="SELL",
        order_type="MARKET",
        quantity=0.01,
        position_side="LONG",
        reduce_only=True,
    )
    params = mock_futures.post.call_args[1]["params"]
    assert params["positionSide"] == "LONG"
    assert params["reduceOnly"] == "true"


# ── Order Management ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_order(demo, mock_spot):
    mock_spot.get.return_value = {"orderId": 1, "status": "FILLED"}
    result = await demo.get_order("BTCUSDT", 1, Market.SPOT)
    assert result["status"] == "FILLED"


@pytest.mark.asyncio
async def test_cancel_order(demo, mock_spot):
    mock_spot.delete.return_value = {"orderId": 1, "status": "CANCELED"}
    result = await demo.cancel_order("BTCUSDT", 1, Market.SPOT)
    assert result["status"] == "CANCELED"


@pytest.mark.asyncio
async def test_open_orders(demo, mock_spot):
    mock_spot.get.return_value = [{"orderId": 1}, {"orderId": 2}]
    result = await demo.open_orders("BTCUSDT", Market.SPOT)
    assert len(result) == 2


# ── Futures Positions ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_positions(demo, mock_futures):
    mock_futures.get.return_value = [{"symbol": "BTCUSDT", "positionAmt": "0.01"}]
    result = await demo.positions("BTCUSDT")
    assert len(result) == 1


@pytest.mark.asyncio
async def test_change_leverage(demo, mock_futures):
    mock_futures.post.return_value = {"leverage": 10}
    result = await demo.change_leverage("BTCUSDT", 10)
    assert result["leverage"] == 10


@pytest.mark.asyncio
async def test_change_margin_type(demo, mock_futures):
    mock_futures.post.return_value = {"code": 200}
    await demo.change_margin_type("BTCUSDT", "ISOLATED")
    mock_futures.post.assert_called_once()


# ── Trade History ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_trade_history(demo, mock_spot):
    mock_spot.get.return_value = [{"id": 1, "price": "42000"}]
    result = await demo.trade_history("BTCUSDT", Market.SPOT)
    assert len(result) == 1


# ── Wallet ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_transfer(demo, mock_spot):
    mock_spot.post.return_value = {"tranId": 123}
    await demo.transfer("USDT", 100, "SPOT", "FUTURES")
    mock_spot.post.assert_called_once()


# ── Connectivity ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ping(demo, mock_spot):
    mock_spot.get.return_value = {}
    result = await demo.ping(Market.SPOT)
    assert result == {}


@pytest.mark.asyncio
async def test_server_time(demo, mock_spot):
    mock_spot.get.return_value = {"serverTime": 9999}
    result = await demo.server_time(Market.SPOT)
    assert result["serverTime"] == 9999


# ── Pydantic models ──────────────────────────────────────────────────────


def test_order_response_model():
    order = OrderResponse(symbol="BTCUSDT", order_id=1, side="BUY", type="MARKET")
    assert order.symbol == "BTCUSDT"
    assert order.market == "spot"


def test_balance_info_model():
    bal = BalanceInfo(asset="USDT", free="10000", locked="0")
    assert bal.asset == "USDT"


# ── create_demo_client ────────────────────────────────────────────────────


def test_create_demo_client_with_args():
    with patch("binance_demo.DemoBinanceClient"):
        demo = create_demo_client(api_key="k", api_secret="s")
        assert isinstance(demo, DemoTrading)


def test_create_demo_client_missing_credentials():
    with patch.dict(
        os.environ, {"BINANCE_DEMO_API_KEY": "", "BINANCE_DEMO_SECRET": ""}, clear=True
    ):
        with pytest.raises(BinanceAPIError, match="required"):
            create_demo_client()


# ── Lifecycle ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_close(demo, mock_spot, mock_futures):
    await demo.close()
    mock_spot.close.assert_called_once()
    mock_futures.close.assert_called_once()


@pytest.mark.asyncio
async def test_context_manager(mock_spot, mock_futures):
    demo = DemoTrading(spot_client=mock_spot, futures_client=mock_futures)
    async with demo as d:
        assert d is demo
