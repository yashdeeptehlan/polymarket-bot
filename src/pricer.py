"""
pricer.py

Fetches real-world reference prices from public APIs (no API key required).
Used by signals.py to validate Polymarket prices against reality.

Public functions:
    get_crypto_price(coin_id: str) -> float   — any CoinGecko coin id
    get_btc_price()                -> float   — convenience wrapper for BTC
"""

from __future__ import annotations

import aiohttp
from loguru import logger

_COINGECKO_BASE = "https://api.coingecko.com/api/v3"
_TIMEOUT = aiohttp.ClientTimeout(total=10)


async def get_crypto_price(coin_id: str) -> float:
    """
    Fetch the current USD price of any CoinGecko coin id.

    Common ids: "bitcoin", "ethereum", "solana", "ripple"
    Full list:  https://api.coingecko.com/api/v3/coins/list

    Raises:
        ValueError  — if the coin_id is not found in the response
        aiohttp.ClientError — on network failure
    """
    url = f"{_COINGECKO_BASE}/simple/price"
    params = {"ids": coin_id, "vs_currencies": "usd"}

    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        async with session.get(url, params=params) as resp:
            resp.raise_for_status()
            data = await resp.json()

    if coin_id not in data:
        raise ValueError(
            f"CoinGecko returned no data for coin_id={coin_id!r}. "
            f"Response keys: {list(data.keys())}"
        )

    price = data[coin_id]["usd"]
    logger.debug(f"[pricer] {coin_id} = ${price:,.2f}")
    return float(price)


async def get_btc_price() -> float:
    """Fetch current BTC/USD spot price from CoinGecko."""
    return await get_crypto_price("bitcoin")
