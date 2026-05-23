"""Unit tests for binance_client.py — DemoBinanceClient with mocked HTTP."""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from binance_client import (
    BinanceAPIError,
    DemoBinanceClient,
    SPOT_BASE_URL,
)


# ── Fixtures ──────────────────────────────────────────────────────────────


@pytest.fixture
def client():
    """Create a DemoBinanceClient with fake credentials."""
    c = DemoBinanceClient(
        api_key="test_api_key",
        api_secret="test_api_secret",
        base_url=SPOT_BASE_URL,
    )
    yield c
    # Cleanup — close the underlying httpx client if not already
    try:
        asyncio.get_event_loop().run_until_complete(c.close())
    except Exception:
        pass


# ── Signing tests ─────────────────────────────────────────────────────────


def test_sign_params_adds_timestamp_and_signature(client):
    params = {"symbol": "BTCUSDT", "side": "BUY"}
    signed = client._sign_params(params)

    assert "timestamp" in signed
    assert "recvWindow" in signed
    assert "signature" in signed
    assert signed["symbol"] == "BTCUSDT"
    assert signed["side"] == "BUY"


def test_sign_params_deterministic(client):
    """Same params + same timestamp should produce same signature."""
    params = {"symbol": "BTCUSDT"}
    signed1 = client._sign_params(params)
    # Extract timestamp to reuse
    ts = signed1["timestamp"]
    params2 = {
        "symbol": "BTCUSDT",
        "timestamp": ts,
        "recvWindow": signed1["recvWindow"],
    }
    query = "&".join(f"{k}={v}" for k, v in sorted(params2.items()))
    import hashlib
    import hmac

    expected_sig = hmac.new(
        b"test_api_secret", query.encode(), hashlib.sha256
    ).hexdigest()
    assert signed1["signature"] == expected_sig


def test_get_headers(client):
    headers = client._get_headers()
    assert headers["X-MBX-APIKEY"] == "test_api_key"


# ── from_env ──────────────────────────────────────────────────────────────


def test_from_env_success():
    with patch.dict(
        os.environ, {"BINANCE_DEMO_API_KEY": "k", "BINANCE_DEMO_SECRET": "s"}
    ):
        c = DemoBinanceClient.from_env()
        assert c.api_key == "k"
        assert c.api_secret == "s"


def test_from_env_missing_key():
    with patch.dict(
        os.environ, {"BINANCE_DEMO_API_KEY": "", "BINANCE_DEMO_SECRET": "s"}, clear=True
    ):
        with pytest.raises(BinanceAPIError, match="must be set"):
            DemoBinanceClient.from_env()


def test_from_env_missing_secret():
    with patch.dict(
        os.environ, {"BINANCE_DEMO_API_KEY": "k", "BINANCE_DEMO_SECRET": ""}, clear=True
    ):
        with pytest.raises(BinanceAPIError, match="must be set"):
            DemoBinanceClient.from_env()


# ── API error handling ────────────────────────────────────────────────────


def test_binance_api_error():
    err = BinanceAPIError(400, -1121, "Invalid symbol")
    assert err.status_code == 400
    assert err.code == -1121
    assert "Invalid symbol" in str(err)


# ── Request with mocked HTTP ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_success(client):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"serverTime": 1234567890}

    with patch.object(client._client, "request", new_callable=AsyncMock) as mock_req:
        mock_req.return_value = mock_response
        result = await client.get("/api/v3/time", signed=False)
        assert result["serverTime"] == 1234567890


@pytest.mark.asyncio
async def test_get_api_error(client):
    mock_response = MagicMock()
    mock_response.status_code = 400
    mock_response.json.return_value = {"code": -1121, "msg": "Invalid symbol"}

    with patch.object(client._client, "request", new_callable=AsyncMock) as mock_req:
        mock_req.return_value = mock_response
        with pytest.raises(BinanceAPIError, match="Invalid symbol"):
            await client.get("/api/v3/ticker/price", params={"symbol": "INVALID"})


@pytest.mark.asyncio
async def test_request_retries_on_429(client):
    """Should retry on 429 and succeed on second attempt."""
    mock_429 = MagicMock()
    mock_429.status_code = 429
    mock_429.headers = {}

    mock_ok = MagicMock()
    mock_ok.status_code = 200
    mock_ok.json.return_value = {"ok": True}

    with patch.object(client._client, "request", new_callable=AsyncMock) as mock_req:
        mock_req.side_effect = [mock_429, mock_ok]
        with patch("binance_client.asyncio.sleep", new_callable=AsyncMock):
            result = await client.get("/api/v3/ping", signed=False)
            assert result == {"ok": True}
            assert mock_req.call_count == 2


# ── Connectivity helpers ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ping(client):
    with patch.object(client, "get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = {}
        await client.ping()
        mock_get.assert_called_once_with("/api/v3/ping", signed=False)


@pytest.mark.asyncio
async def test_server_time(client):
    with patch.object(client, "get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = {"serverTime": 9999}
        result = await client.server_time()
        assert result["serverTime"] == 9999


@pytest.mark.asyncio
async def test_exchange_info(client):
    with patch.object(client, "get", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = {"symbols": []}
        await client.exchange_info(symbol="BTCUSDT")
        mock_get.assert_called_once_with(
            "/api/v3/exchangeInfo", params={"symbol": "BTCUSDT"}, signed=False
        )


# ── Context manager ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_context_manager():
    async with DemoBinanceClient("k", "s", base_url=SPOT_BASE_URL) as c:
        assert c.api_key == "k"
