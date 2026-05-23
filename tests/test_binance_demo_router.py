"""Tests for binance_demo_router.py — FastAPI router endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from binance_demo_router import router
from binance_demo import DemoTrading


@pytest.fixture
def mock_demo():
    """Mock DemoTrading instance."""
    demo = MagicMock(spec=DemoTrading)
    demo.account_info = AsyncMock(return_value={"balances": []})
    demo.balances = AsyncMock(return_value=[])
    demo.market_price = AsyncMock(
        return_value={"symbol": "BTCUSDT", "price": "42000.00"}
    )
    demo.order_book = AsyncMock(return_value={"bids": [], "asks": []})
    demo.klines = AsyncMock(return_value=[])
    demo.open_orders = AsyncMock(return_value=[])
    demo.positions = AsyncMock(return_value=[])
    demo.trade_history = AsyncMock(return_value=[])
    demo.spot_order = AsyncMock(return_value={"orderId": 1})
    demo.futures_order = AsyncMock(return_value={"orderId": 2})
    demo.cancel_order = AsyncMock(return_value={"orderId": 1, "status": "CANCELED"})
    demo.exchange_info = AsyncMock(return_value={"symbols": []})
    demo.close = AsyncMock()
    return demo


@pytest.fixture
def client(mock_demo):
    """Create a TestClient with mocked DemoTrading."""
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router)

    with patch("binance_demo_router._demo", mock_demo):
        with TestClient(app) as c:
            yield c


# ── Ping / Time ──────────────────────────────────────────────────────────


def test_ping(client):
    resp = client.get("/api/v1/binance-demo/ping")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_time(client):
    resp = client.get("/api/v1/binance-demo/time")
    assert resp.status_code == 200
    data = resp.json()
    assert "server_time" in data
    assert "iso" in data


# ── Account ──────────────────────────────────────────────────────────────


def test_get_account(client, mock_demo):
    resp = client.get("/api/v1/binance-demo/account")
    assert resp.status_code == 200
    data = resp.json()
    assert "account_info" in data
    assert "balances" in data


# ── Market Data ───────────────────────────────────────────────────────────


def test_get_market_price(client, mock_demo):
    resp = client.get("/api/v1/binance-demo/market-price?symbol=BTCUSDT")
    assert resp.status_code == 200
    data = resp.json()
    assert data["symbol"] == "BTCUSDT"
    assert data["price"] == 42000.0


def test_get_order_book(client, mock_demo):
    resp = client.get("/api/v1/binance-demo/order-book?symbol=BTCUSDT&limit=5")
    assert resp.status_code == 200
    data = resp.json()
    assert data["symbol"] == "BTCUSDT"


def test_get_klines(client, mock_demo):
    resp = client.get("/api/v1/binance-demo/klines?symbol=BTCUSDT&interval=1h&limit=10")
    assert resp.status_code == 200
    data = resp.json()
    assert data["symbol"] == "BTCUSDT"
    assert data["interval"] == "1h"


# ── Orders ────────────────────────────────────────────────────────────────


def test_get_open_orders(client, mock_demo):
    resp = client.get("/api/v1/binance-demo/open-orders?symbol=BTCUSDT")
    assert resp.status_code == 200
    data = resp.json()
    assert data["symbol"] == "BTCUSDT"


def test_get_positions(client, mock_demo):
    resp = client.get("/api/v1/binance-demo/positions?symbol=BTCUSDT")
    assert resp.status_code == 200
    data = resp.json()
    assert "positions" in data


def test_get_trade_history(client, mock_demo):
    resp = client.get("/api/v1/binance-demo/trade-history?symbol=BTCUSDT")
    assert resp.status_code == 200


# ── Place Order ───────────────────────────────────────────────────────────


def test_place_spot_order(client, mock_demo):
    resp = client.post(
        "/api/v1/binance-demo/order",
        json={
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "LIMIT",
            "quantity": 0.001,
            "price": 40000,
            "market": "spot",
        },
    )
    assert resp.status_code == 200
    assert "order" in resp.json()


def test_place_futures_order(client, mock_demo):
    resp = client.post(
        "/api/v1/binance-demo/order",
        json={
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "MARKET",
            "quantity": 0.01,
            "market": "futures",
        },
    )
    assert resp.status_code == 200


def test_place_limit_order_without_price(client, mock_demo):
    """LIMIT order without price should return 422."""
    resp = client.post(
        "/api/v1/binance-demo/order",
        json={
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "LIMIT",
            "quantity": 0.001,
            "market": "spot",
        },
    )
    assert resp.status_code == 422


# ── Cancel Order ──────────────────────────────────────────────────────────


def test_cancel_order(client, mock_demo):
    resp = client.delete(
        "/api/v1/binance-demo/order?symbol=BTCUSDT&order_id=1&market=spot"
    )
    assert resp.status_code == 200
    assert "result" in resp.json()


# ── Exchange Info ─────────────────────────────────────────────────────────


def test_get_exchange_info(client, mock_demo):
    resp = client.get("/api/v1/binance-demo/exchange-info?market=spot")
    assert resp.status_code == 200
    data = resp.json()
    assert data["market"] == "spot"
