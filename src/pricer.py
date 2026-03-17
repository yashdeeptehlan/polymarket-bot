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
    get_gold_price()                   — XAU/USD via Yahoo Finance GC=F
    get_silver_price()                 — XAG/USD via Yahoo Finance SI=F
    get_crude_oil_price()              — not available; returns None

    fetch_spot_prices(assets)          — fetch only what's needed, returns
                                         dict[asset_name -> float | None]

ASSET NAME MAP (used as keys in fetch_spot_prices return value):
    "bitcoin", "ethereum", "ripple", "hyperliquid", "solana"
    "gold"      — XAU/USD (Yahoo Finance GC=F futures)
    "silver"    — XAG/USD (Yahoo Finance SI=F futures)
    "crude_oil" → always None (no free unauthenticated source)
"""

from __future__ import annotations

import asyncio
import os
from typing import Optional

import aiohttp
from loguru import logger

_COINGECKO_URL  = "https://api.coingecko.com/api/v3/simple/price"
_YAHOO_CHART    = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
_YAHOO_HEADERS  = {"User-Agent": "Mozilla/5.0"}
_TIMEOUT        = aiohttp.ClientTimeout(total=10)

# Stale-cache fallback for CoinGecko 429 responses.
# Keyed by frozenset(coin_ids) → (timestamp, result_dict).
# Shared across both get_crypto_prices() and get_ticker_prices().
import time as _time
_cg_cache: dict[frozenset, tuple[float, dict]] = {}

# Map our internal asset names → CoinGecko coin ids
_COINGECKO_IDS: dict[str, str] = {
    "bitcoin":      "bitcoin",
    "ethereum":     "ethereum",
    "ripple":       "ripple",
    "hyperliquid":  "hyperliquid",
    "solana":       "solana",
}

# Map our internal commodity names → Yahoo Finance ticker symbols
_YAHOO_SYMBOLS: dict[str, str] = {
    "gold":   "GC=F",   # Gold futures (XAU/USD)
    "silver": "SI=F",   # Silver futures (XAG/USD)
}


# ---------------------------------------------------------------------------
# Low-level fetchers
# ---------------------------------------------------------------------------

async def get_crypto_prices(
    coin_ids: list[str],
    session: aiohttp.ClientSession | None = None,
    params_extra: dict | None = None,
) -> dict[str, float]:
    """
    Batch-fetch USD prices for multiple CoinGecko coin ids in a single request.
    Returns a dict of coin_id → price. Missing ids are omitted (not raised).

    On 429: waits COINGECKO_RETRY_DELAY seconds (default 60) and retries once.
    If still 429, returns stale cache if available, else {}.
    Pass an existing session to avoid creating a new one per call.
    """
    if not coin_ids:
        return {}
    retry_delay = int(os.getenv("COINGECKO_RETRY_DELAY", "60"))
    cache_key   = frozenset(coin_ids)
    params = {"ids": ",".join(coin_ids), "vs_currencies": "usd"}
    if params_extra:
        params.update(params_extra)

    async def _fetch(sess: aiohttp.ClientSession) -> dict | None:
        """Returns parsed data dict on success, None on 429, raises on other errors."""
        async with sess.get(_COINGECKO_URL, params=params) as resp:
            if resp.status == 429:
                return None
            resp.raise_for_status()
            return await resp.json()

    async def _do(sess: aiohttp.ClientSession) -> dict[str, float]:
        try:
            data = await _fetch(sess)
            if data is None:
                # First 429 — wait and retry once
                logger.warning(
                    f"[pricer] CoinGecko rate limited (429), "
                    f"waiting {retry_delay}s then retrying…"
                )
                await asyncio.sleep(retry_delay)
                try:
                    data = await _fetch(sess)
                except aiohttp.ClientError:
                    data = None
            if data is None:
                # Still 429 — fall back to stale cache
                cached = _cg_cache.get(cache_key)
                if cached:
                    age = int(_time.monotonic() - cached[0])
                    logger.warning(
                        f"[pricer] CoinGecko rate limited, "
                        f"using cached prices ({age}s old)"
                    )
                    return cached[1]
                logger.warning("[pricer] CoinGecko rate limited, no cached prices available")
                return {}
        except aiohttp.ClientError as exc:
            logger.warning(f"[pricer] CoinGecko request failed: {exc}")
            return {}

        result = {}
        for cid in coin_ids:
            if cid in data:
                val = data[cid].get("usd") if isinstance(data[cid], dict) else data[cid]
                if val is not None:
                    result[cid] = float(val)
                    logger.debug(f"[pricer] {cid} = ${result[cid]:,.4f}")
            else:
                logger.warning(f"[pricer] CoinGecko returned no data for {cid!r}")

        if result:
            _cg_cache[cache_key] = (_time.monotonic(), result)
        return result

    if session is not None:
        return await _do(session)
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as sess:
        return await _do(sess)


async def get_crypto_price(coin_id: str) -> float:
    """Fetch a single coin's USD price. Raises ValueError if not found."""
    result = await get_crypto_prices([coin_id])
    if coin_id not in result:
        raise ValueError(f"CoinGecko returned no data for coin_id={coin_id!r}")
    return result[coin_id]


def _yahoo_disabled() -> bool:
    """Check env to skip Yahoo (undocumented API; can break outside market hours)."""
    return os.getenv("DISABLE_YAHOO_COMMODITIES", "").lower() in ("1", "true", "yes")


async def _get_yahoo_price(
    symbol: str,
    label: str,
    session: aiohttp.ClientSession | None = None,
) -> Optional[float]:
    """
    Fetch the latest market price for a Yahoo Finance ticker symbol.
    Uses the public chart API (no key required). Can break outside market hours.
    Returns None on any failure rather than raising.
    Set DISABLE_YAHOO_COMMODITIES=true to skip gold/silver and avoid failures.
    Pass an existing session to avoid creating a new one per call.
    """
    if _yahoo_disabled():
        logger.debug(f"[pricer] {label} ({symbol}) skipped (DISABLE_YAHOO_COMMODITIES)")
        return None
    url = _YAHOO_CHART.format(symbol)

    async def _do(sess: aiohttp.ClientSession) -> Optional[float]:
        try:
            async with sess.get(url, headers=_YAHOO_HEADERS) as resp:
                resp.raise_for_status()
                data = await resp.json()
            price = float(
                data["chart"]["result"][0]["meta"]["regularMarketPrice"]
            )
            if price > 0:
                logger.debug(f"[pricer] {label} ({symbol}) = ${price:,.4f}")
                return price
            logger.warning(f"[pricer] Yahoo {symbol} returned price={price}")
            return None
        except Exception as exc:
            logger.warning(
                f"[pricer] {label} ({symbol}) unavailable: {exc}. "
                "Yahoo chart API is undocumented; set DISABLE_YAHOO_COMMODITIES=true to skip."
            )
            return None

    if session is not None:
        return await _do(session)
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as sess:
        return await _do(sess)


async def get_gold_price() -> Optional[float]:
    """Fetch XAU/USD via Yahoo Finance GC=F (gold futures). Returns None on failure."""
    return await _get_yahoo_price("GC=F", "gold")


async def get_silver_price() -> Optional[float]:
    """Fetch XAG/USD via Yahoo Finance SI=F (silver futures). Returns None on failure."""
    return await _get_yahoo_price("SI=F", "silver")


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

    Combines crypto into a single CoinGecko batch call; fetches commodities
    (gold, silver) concurrently via Yahoo Finance. All requests share one session.

    Example:
        prices = await fetch_spot_prices({"bitcoin", "ripple", "gold", "silver"})
        # {"bitcoin": 72085.0, "ripple": 1.41, "gold": 5023.1, "silver": 80.64}
    """
    result: dict[str, Optional[float]] = {}
    crypto_assets    = [a for a in assets if a in _COINGECKO_IDS]
    commodity_assets = [a for a in assets if a in _YAHOO_SYMBOLS]
    other_assets     = assets - set(crypto_assets) - set(commodity_assets)

    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        # Batch-fetch all cryptos in one request
        if crypto_assets:
            coin_ids = [_COINGECKO_IDS[a] for a in crypto_assets]
            try:
                raw = await get_crypto_prices(coin_ids, session=session)
                id_to_asset = {v: k for k, v in _COINGECKO_IDS.items()}
                for cid, price in raw.items():
                    asset = id_to_asset.get(cid, cid)
                    result[asset] = price
            except Exception as exc:
                logger.warning(f"[pricer] batch crypto fetch failed: {exc}")
                for a in crypto_assets:
                    result[a] = None

        # Commodities via Yahoo Finance (concurrent, shared session)
        if commodity_assets:
            commodity_tasks = {
                a: asyncio.create_task(
                    _get_yahoo_price(_YAHOO_SYMBOLS[a], a, session=session)
                )
                for a in commodity_assets
            }
            prices = await asyncio.gather(*commodity_tasks.values(), return_exceptions=True)
            for asset, price in zip(commodity_tasks.keys(), prices):
                result[asset] = price if not isinstance(price, Exception) else None

    # crude_oil (always None — kept for interface compatibility)
    if "crude_oil" in other_assets:
        result["crude_oil"] = None

    return result


# ---------------------------------------------------------------------------
# Ticker bar: prices + 24h change for dashboard display
# ---------------------------------------------------------------------------

# Assets shown in the ticker bar
_TICKER_CRYPTOS: dict[str, str] = {
    "bitcoin":     "bitcoin",
    "ethereum":    "ethereum",
    "solana":      "solana",
    "ripple":      "ripple",
    "hyperliquid": "hyperliquid",
}


async def get_ticker_prices() -> dict[str, dict]:
    """
    Fetch current prices and 24h % change for the dashboard ticker bar.
    Returns: {asset_name: {"price": float | None, "change_24h": float | None}}
    Assets: bitcoin, ethereum, solana, ripple, hyperliquid, gold, silver
    """
    all_assets = list(_TICKER_CRYPTOS.keys()) + ["gold", "silver"]
    result: dict[str, dict] = {a: {"price": None, "change_24h": None} for a in all_assets}

    # All requests share one session
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        # Single CoinGecko request with 24h change included.
        # Delegates to get_crypto_prices() for retry + stale-cache logic;
        # passes include_24hr_change via params_extra so the response shape
        # includes usd_24h_change alongside usd.
        coin_ids   = list(_TICKER_CRYPTOS.values())
        retry_delay = int(os.getenv("COINGECKO_RETRY_DELAY", "60"))
        cache_key   = frozenset(coin_ids)
        params = {
            "ids": ",".join(coin_ids),
            "vs_currencies": "usd",
            "include_24hr_change": "true",
        }

        async def _fetch_ticker(sess: aiohttp.ClientSession) -> dict | None:
            async with sess.get(_COINGECKO_URL, params=params) as resp:
                if resp.status == 429:
                    return None
                resp.raise_for_status()
                return await resp.json()

        try:
            data = await _fetch_ticker(session)
            if data is None:
                logger.warning(
                    f"[pricer] CoinGecko rate limited (429), "
                    f"waiting {retry_delay}s then retrying…"
                )
                await asyncio.sleep(retry_delay)
                try:
                    data = await _fetch_ticker(session)
                except Exception:
                    data = None
            if data is None:
                cached = _cg_cache.get(cache_key)
                if cached:
                    age = int(_time.monotonic() - cached[0])
                    logger.warning(
                        f"[pricer] CoinGecko rate limited, "
                        f"using cached prices ({age}s old)"
                    )
                    # cached[1] is coin_id → price (float); rebuild ticker shape
                    id_to_asset = {v: k for k, v in _TICKER_CRYPTOS.items()}
                    for cid, price in cached[1].items():
                        asset = id_to_asset.get(cid)
                        if asset:
                            result[asset]["price"] = price
                else:
                    logger.warning("[pricer] CoinGecko rate limited, no cached ticker prices")
            else:
                id_to_asset = {v: k for k, v in _TICKER_CRYPTOS.items()}
                simple_cache: dict[str, float] = {}
                for cid, info in data.items():
                    asset = id_to_asset.get(cid)
                    if asset:
                        price = info.get("usd")
                        chg   = info.get("usd_24h_change")
                        result[asset]["price"]     = float(price) if price else None
                        result[asset]["change_24h"] = round(float(chg), 4) if chg is not None else None
                    if info.get("usd"):
                        simple_cache[cid] = float(info["usd"])
                if simple_cache:
                    _cg_cache[cache_key] = (_time.monotonic(), simple_cache)
        except Exception as exc:
            logger.warning(f"[pricer] Ticker crypto fetch failed: {exc}")

        # Yahoo Finance: get price + previousClose for 24h change (shared session)
        async def _yahoo_ticker(symbol: str, label: str) -> tuple:
            if _yahoo_disabled():
                return None, None
            url = _YAHOO_CHART.format(symbol)
            try:
                async with session.get(url, headers=_YAHOO_HEADERS) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
                meta = data["chart"]["result"][0]["meta"]
                price = float(meta.get("regularMarketPrice", 0))
                prev = float(meta.get("previousClose") or meta.get("chartPreviousClose") or 0)
                change = round((price - prev) / prev * 100, 4) if prev else None
                return (price if price > 0 else None), change
            except Exception as exc:
                logger.warning(f"[pricer] Ticker {label} ({symbol}) failed: {exc}")
                return None, None

        gold_p, gold_c = await _yahoo_ticker("GC=F", "gold")
        silver_p, silver_c = await _yahoo_ticker("SI=F", "silver")

    result["gold"]   = {"price": gold_p,   "change_24h": gold_c}
    result["silver"] = {"price": silver_p, "change_24h": silver_c}

    return result
