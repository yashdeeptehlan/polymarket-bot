"""
pricer.py

Fetches real-world reference prices from public APIs (no API key required).
Used by signals.py to validate Polymarket signal prices against reality.

Public functions:
    get_crypto_price(coin_id)          — single CoinGecko coin
    get_crypto_prices(coin_ids)        — batch fetch, one HTTP request
    get_btc_price()                    — BTC/USD
    get_eth_price()                    — ETH/USD
    get_xrp_price()                    — XRP/USD
    get_gold_price()                   — XAU/USD via metals.live (free, no key)
    get_crude_oil_price()              — not available; returns None

    fetch_spot_prices(assets)          — fetch only what's needed, returns
                                         dict[asset_name -> float | None]

ASSET NAME MAP (used as keys in fetch_spot_prices return value):
    "bitcoin", "ethereum", "ripple", "hyperliquid", "solana"
    "gold"
    "crude_oil"  → always None (no free unauthenticated source)
"""

from __future__ import annotations

import asyncio
from typing import Optional

import aiohttp
from loguru import logger

_COINGECKO_URL  = "https://api.coingecko.com/api/v3/simple/price"
_METALS_LIVE_URL = "https://api.metals.live/v1/spot/gold"
_TIMEOUT        = aiohttp.ClientTimeout(total=10)

# Map our internal asset names → CoinGecko coin ids
_COINGECKO_IDS: dict[str, str] = {
    "bitcoin":      "bitcoin",
    "ethereum":     "ethereum",
    "ripple":       "ripple",
    "hyperliquid":  "hyperliquid",
    "solana":       "solana",
}


# ---------------------------------------------------------------------------
# Low-level fetchers
# ---------------------------------------------------------------------------

async def get_crypto_prices(coin_ids: list[str]) -> dict[str, float]:
    """
    Batch-fetch USD prices for multiple CoinGecko coin ids in a single request.
    Returns a dict of coin_id → price. Missing ids are omitted (not raised).
    """
    if not coin_ids:
        return {}
    params = {"ids": ",".join(coin_ids), "vs_currencies": "usd"}
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        async with session.get(_COINGECKO_URL, params=params) as resp:
            resp.raise_for_status()
            data = await resp.json()

    result = {}
    for cid in coin_ids:
        if cid in data:
            result[cid] = float(data[cid]["usd"])
            logger.debug(f"[pricer] {cid} = ${result[cid]:,.4f}")
        else:
            logger.warning(f"[pricer] CoinGecko returned no data for {cid!r}")
    return result


async def get_crypto_price(coin_id: str) -> float:
    """Fetch a single coin's USD price. Raises ValueError if not found."""
    result = await get_crypto_prices([coin_id])
    if coin_id not in result:
        raise ValueError(f"CoinGecko returned no data for coin_id={coin_id!r}")
    return result[coin_id]


async def get_gold_price() -> Optional[float]:
    """
    Fetch XAU/USD spot price from metals.live (free, no API key).
    Returns None on failure rather than raising.
    """
    try:
        async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
            async with session.get(_METALS_LIVE_URL) as resp:
                resp.raise_for_status()
                data = await resp.json()
        # Response is a list of dicts: [{"gold": 2950.5, ...}]
        if isinstance(data, list) and data:
            price = float(data[0].get("gold") or data[0].get("price") or 0)
        elif isinstance(data, dict):
            price = float(data.get("gold") or data.get("price") or 0)
        else:
            price = 0.0
        if price > 0:
            logger.debug(f"[pricer] gold = ${price:,.2f}")
            return price
        logger.warning(f"[pricer] metals.live returned unexpected shape: {data}")
        return None
    except Exception as exc:
        logger.warning(f"[pricer] gold price fetch failed: {exc}")
        return None


async def get_crude_oil_price() -> None:
    """Crude oil price is not available from a free unauthenticated source."""
    logger.debug("[pricer] crude_oil price: UNKNOWN (no free public endpoint)")
    return None


# Convenience wrappers
async def get_btc_price() -> float:
    return await get_crypto_price("bitcoin")

async def get_eth_price() -> float:
    return await get_crypto_price("ethereum")

async def get_xrp_price() -> float:
    return await get_crypto_price("ripple")


# ---------------------------------------------------------------------------
# High-level: fetch only what the caller needs
# ---------------------------------------------------------------------------

async def fetch_spot_prices(assets: set[str]) -> dict[str, Optional[float]]:
    """
    Fetch spot prices for a set of asset names.
    Returns dict[asset_name -> price | None].

    Combines crypto into a single CoinGecko batch call; fetches gold and
    crude_oil separately.

    Example:
        prices = await fetch_spot_prices({"bitcoin", "ripple", "gold"})
        # {"bitcoin": 70370.0, "ripple": 2.31, "gold": 2951.0}
    """
    result: dict[str, Optional[float]] = {}
    crypto_assets = [a for a in assets if a in _COINGECKO_IDS]
    other_assets  = assets - set(crypto_assets)

    # Batch-fetch all cryptos in one request
    if crypto_assets:
        coin_ids = [_COINGECKO_IDS[a] for a in crypto_assets]
        try:
            raw = await get_crypto_prices(coin_ids)
            # Map back from coin_id → asset name
            id_to_asset = {v: k for k, v in _COINGECKO_IDS.items()}
            for cid, price in raw.items():
                asset = id_to_asset.get(cid, cid)
                result[asset] = price
        except Exception as exc:
            logger.warning(f"[pricer] batch crypto fetch failed: {exc}")
            for a in crypto_assets:
                result[a] = None

    # Individual non-crypto assets
    fetch_map = {
        "gold":      get_gold_price,
        "crude_oil": get_crude_oil_price,
    }
    other_tasks = {
        a: asyncio.create_task(fetch_map[a]())
        for a in other_assets if a in fetch_map
    }
    if other_tasks:
        prices = await asyncio.gather(*other_tasks.values(), return_exceptions=True)
        for asset, price in zip(other_tasks.keys(), prices):
            result[asset] = price if not isinstance(price, Exception) else None

    return result
