"""
scanner.py

Fetches and filters active markets from the Polymarket Gamma API.

Note on API choice: the CLOB API (py-clob-client) handles order execution but
does NOT expose volume or liquidity in its market listings. The Gamma API
(gamma-api.polymarket.com) is the canonical public source for market metadata
including volume, liquidity, and outcome prices. The CLOB client will be used
in later modules for placing and managing orders.

Entry point: MarketScanner.scan() -> list[dict]
"""

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import aiohttp
from loguru import logger
from tenacity import (
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

GAMMA_API_BASE = "https://gamma-api.polymarket.com"
_PAGE_SIZE = 100


class MarketScanner:
    def __init__(self):
        self.scan_interval  = int(os.getenv("SCAN_INTERVAL_SECONDS", 60))
        self.min_liquidity  = float(os.getenv("MIN_LIQUIDITY", 500))
        self.min_days_out   = int(os.getenv("SCANNER_MIN_DAYS_OUT", 5))
        self.max_pages      = int(os.getenv("SCAN_MAX_PAGES", 0))
        # Per-page HTTP timeout in seconds.  Railway's network can be slower
        # than local dev; set SCAN_TIMEOUT=300 in Railway env to avoid
        # individual page fetches timing out mid-scan.
        self.page_timeout   = int(os.getenv("SCAN_TIMEOUT", 30))
        self.page_delay     = float(os.getenv("SCAN_PAGE_DELAY", 0.2))
        self.pages_fetched  = 0   # pages fetched in the last scan() call
        self._session: aiohttp.ClientSession | None = None

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    async def _session_get(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.page_timeout)
            self._session = aiohttp.ClientSession(
                timeout=timeout,
                headers={"Connection": "keep-alive"},
            )
        return self._session

    async def close(self) -> None:
        """Release the underlying HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()

    # ------------------------------------------------------------------
    # Fetching
    # ------------------------------------------------------------------

    async def _fetch_page(
        self, session: aiohttp.ClientSession, offset: int
    ) -> list[dict]:
        """Fetch one page of active, non-closed markets ordered by volume."""
        params = {
            "active": "true",
            "closed": "false",
            "limit": _PAGE_SIZE,
            "offset": offset,
            "order": "volume",
            "ascending": "false",
        }
        async with session.get(f"{GAMMA_API_BASE}/markets", params=params) as resp:
            resp.raise_for_status()
            return await resp.json()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(min=1, max=10),
        retry=retry_if_exception_type((aiohttp.ClientError, asyncio.TimeoutError)),
    )
    async def _fetch_page_retrying(
        self, session: aiohttp.ClientSession, offset: int
    ) -> list[dict]:
        """Fetch one page with up to 3 retries on network errors or timeouts."""
        return await self._fetch_page(session, offset)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(min=1, max=10),
        retry=retry_if_exception_type((aiohttp.ClientError, asyncio.TimeoutError)),
    )
    async def _fetch_page_stale_retrying(
        self,
        session: aiohttp.ClientSession,
        offset: int,
        end_date_min: str,
        end_date_max: str,
    ) -> list[dict]:
        """Fetch one page of stale markets with date filter; up to 3 retries."""
        return await self._fetch_page_stale(
            session, offset, end_date_min, end_date_max
        )

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_outcome_prices(raw) -> tuple[float | None, float | None]:
        """
        outcomePrices comes back as either a JSON string '["0.97","0.03"]'
        or already a list. Returns (yes_price, no_price).
        """
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                return None, None
        if not isinstance(raw, list):
            return None, None
        yes = float(raw[0]) if len(raw) > 0 else None
        no = float(raw[1]) if len(raw) > 1 else None
        return yes, no

    def _parse_market(self, raw: dict) -> dict | None:
        """
        Convert a raw Gamma API market dict to our internal format.
        Returns None if the market should be skipped.
        """
        try:
            liquidity = float(raw.get("liquidity") or 0)
            if liquidity < self.min_liquidity:
                return None

            # Double-check status flags (belt-and-suspenders beyond query params)
            if not raw.get("active") or raw.get("closed"):
                return None

            # Exclude markets resolving in less than min_days_out days
            end_date = raw.get("endDate", "")
            if end_date:
                try:
                    end_dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
                    days_left = (end_dt - datetime.now(timezone.utc)).total_seconds() / 86_400
                    if days_left < self.min_days_out:
                        return None
                except ValueError:
                    pass

            yes_price, no_price = self._parse_outcome_prices(
                raw.get("outcomePrices", [])
            )

            return {
                "market_id": str(raw["id"]),
                "question": raw.get("question", ""),
                "yes_price": yes_price,
                "no_price": no_price,
                "volume": float(raw.get("volume") or 0),
                "liquidity": liquidity,
                "end_date": raw.get("endDate", ""),
            }
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning(f"Skipping malformed market {raw.get('id')}: {exc}")
            return None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def _paginate(
        self,
        parse_fn,

        label: str,
    ) -> list[dict]:
        """
        Generic paginator: fetch all pages with per-page retry, apply
        parse_fn, return results. Stops on 3 consecutive failures or when
        SCAN_MAX_PAGES pages have been fetched (0 = unlimited, the default).
        """
        session = await self._session_get()
        results: list[dict] = []
        offset = 0
        consecutive_failures = 0
        pages_fetched = 0

        while True:
            if self.max_pages and pages_fetched >= self.max_pages:
                logger.warning(
                    f"[{label}] Reached SCAN_MAX_PAGES={self.max_pages} — "
                    "stopping pagination. Set SCAN_MAX_PAGES=0 to disable cap."
                )
                break

            try:
                page = await self._fetch_page_retrying(session, offset)
                consecutive_failures = 0
            except RetryError as exc:
                consecutive_failures += 1
                logger.error(
                    f"[{label}] offset={offset} failed after 3 attempts: "
                    f"{exc.last_attempt.exception()}. Skipping page "
                    f"({consecutive_failures} consecutive failure(s))."
                )
                if consecutive_failures >= 3:
                    logger.error(f"[{label}] 3 consecutive failures — stopping pagination.")
                    break
                offset += _PAGE_SIZE
                continue

            pages_fetched += 1

            if not page:
                break

            for raw in page:
                market = parse_fn(raw)
                if market:
                    results.append(market)

            logger.debug(
                f"[{label}] offset={offset}: {len(page)} fetched, "
                f"{len(results)} passing filter so far"
            )

            # Heartbeat every 25 pages — generates log activity that keeps
            # Railway's TCP idle timeout from killing the connection mid-scan.
            if pages_fetched % 25 == 0:
                logger.info(
                    f"[scan] heartbeat: {pages_fetched} pages, "
                    f"{len(results)} markets so far"
                )

            if len(page) < _PAGE_SIZE:
                break
            offset += _PAGE_SIZE

            # Small inter-page delay — keeps the connection alive on Railway
            # and avoids hitting Gamma API rate limits.
            # Default 0.2s adds ~77s to a full 385-page scan; configurable
            # via SCAN_PAGE_DELAY env var (set 0 to disable).
            if self.page_delay > 0:
                await asyncio.sleep(self.page_delay)

        self.pages_fetched = pages_fetched
        return results

    @staticmethod
    def _dedup(results: list[dict], label: str) -> list[dict]:
        """Deduplicate by market_id, keeping first occurrence. Logs count removed."""
        seen: dict[str, dict] = {}
        for m in results:
            mid = m["market_id"]
            if mid not in seen:
                seen[mid] = m
        dupes = len(results) - len(seen)
        if dupes:
            logger.info(f"[{label}] Removed {dupes} duplicate market(s)")
        return list(seen.values())

    async def scan(self) -> list[dict]:
        """
        Fetch all active markets from the Gamma API, apply liquidity filter,
        deduplicate by market_id, and return a list of normalized market dicts.
        """
        logger.debug("Starting market scan...")
        results = await self._paginate(self._parse_market, "scan")
        results = self._dedup(results, "scan")
        logger.info(
            f"Scan complete: {len(results)} markets with "
            f"liquidity >= ${self.min_liquidity:,.0f}"
        )
        return results

    async def _fetch_page_stale(
        self,
        session: aiohttp.ClientSession,
        offset: int,
        end_date_min: str,
        end_date_max: str,
    ) -> list[dict]:
        """Fetch one page of active markets with end_date in [end_date_min, end_date_max]."""
        params = {
            "active": "true",
            "closed": "false",
            "limit": _PAGE_SIZE,
            "offset": offset,
            "order": "volume",
            "ascending": "false",
            "end_date_min": end_date_min,
            "end_date_max": end_date_max,
        }
        async with session.get(f"{GAMMA_API_BASE}/markets", params=params) as resp:
            resp.raise_for_status()
            return await resp.json()

    async def scan_stale(self, days_back: int = 7) -> list[dict]:
        """
        Fetch active markets whose end_date is between `days_back` days ago
        and now — markets that should have resolved but are still trading.
        Uses Gamma API end_date_min/end_date_max so we don't fetch the full catalogue.
        Returns the same normalized dict format as scan().
        """
        now = datetime.now(timezone.utc)
        window_start = now - timedelta(days=days_back)
        end_date_min = window_start.strftime("%Y-%m-%dT%H:%M:%SZ")
        end_date_max = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        def _parse_stale(raw: dict) -> dict | None:
            try:
                liquidity = float(raw.get("liquidity") or 0)
                if liquidity < self.min_liquidity:
                    return None
                if not raw.get("active") or raw.get("closed"):
                    return None

                end_date = raw.get("endDate", "")
                if not end_date:
                    return None

                yes_price, no_price = self._parse_outcome_prices(
                    raw.get("outcomePrices", [])
                )
                return {
                    "market_id": str(raw["id"]),
                    "question":  raw.get("question", ""),
                    "yes_price": yes_price,
                    "no_price":  no_price,
                    "volume":    float(raw.get("volume") or 0),
                    "liquidity": liquidity,
                    "end_date":  end_date,
                }
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning(f"Skipping malformed market {raw.get('id')}: {exc}")
                return None

        logger.debug(
            f"Starting stale market scan (last {days_back} days, "
            f"end_date_min={end_date_min}, end_date_max={end_date_max})..."
        )
        session = await self._session_get()
        results: list[dict] = []
        offset = 0
        consecutive_failures = 0

        while True:
            try:
                page = await self._fetch_page_stale_retrying(
                    session, offset, end_date_min, end_date_max
                )
                consecutive_failures = 0
            except RetryError as exc:
                consecutive_failures += 1
                logger.error(
                    f"[scan_stale] offset={offset} failed after 3 attempts: "
                    f"{exc.last_attempt.exception()}. Stopping."
                )
                if consecutive_failures >= 3:
                    break
                offset += _PAGE_SIZE
                continue

            if not page:
                break
            for raw in page:
                market = _parse_stale(raw)
                if market:
                    results.append(market)
            if len(page) < _PAGE_SIZE:
                break
            offset += _PAGE_SIZE

        results = self._dedup(results, "scan_stale")
        logger.info(
            f"Stale scan complete: {len(results)} markets expired in last "
            f"{days_back}d with liquidity >= ${self.min_liquidity:,.0f}"
        )
        return results

    async def run(self, callback) -> None:
        """
        Continuously scan markets on `scan_interval` and pass results to
        `callback(markets: list[dict])`. Runs until cancelled.
        """
        try:
            while True:
                try:
                    markets = await self.scan()
                    await callback(markets)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.error(f"Scanner cycle error: {exc}")
                await asyncio.sleep(self.scan_interval)
        finally:
            await self.close()
