"""
backcheck.py

Reviews all currently open paper-trade positions by:
  1. Reading logs/paper_trades.jsonl to find unclosed positions
  2. Fetching each market's current yes_price and end_date from the Gamma API
  3. Computing unrealized P&L using the same shares-based formula as PaperTrader
  4. Flagging markets whose end_date has passed as NEEDS REVIEW
  5. Printing a formatted table to console
  6. Saving the report to logs/portfolio_report.txt

P&L formula (matches paper_trade.py):
    profit = (current_price - entry_price) * shares
    where shares = size_usdc / entry_price
    current_price = yes_price  if signal_type == YES
                  = no_price   if signal_type == NO  (no_price = 1 - yes_price)

Usage:
    python -m src.backcheck
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import aiohttp
from loguru import logger

_GAMMA_BASE       = "https://gamma-api.polymarket.com"
_TRADE_LOG        = Path("logs/paper_trades.jsonl")
_REPORT_PATH      = Path("logs/portfolio_report.txt")
_TIMEOUT          = aiohttp.ClientTimeout(total=15)
_CONCURRENCY      = 10   # max parallel market fetches


# ---------------------------------------------------------------------------
# Step 1 — Reconstruct open positions from JSONL
# ---------------------------------------------------------------------------

def load_open_positions(path: Path) -> list[dict]:
    """
    Replay the trade log: track every open, remove every close.
    Returns a list of open-position dicts from event=open records.
    """
    if not path.exists():
        logger.warning(f"Trade log not found: {path}")
        return []

    opened: dict[str, dict] = {}
    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            mid = record.get("market_id")
            if record.get("event") == "open":
                opened[mid] = record
            elif record.get("event") == "close":
                opened.pop(mid, None)

    return list(opened.values())


# ---------------------------------------------------------------------------
# Step 2 — Fetch live market data from Gamma API
# ---------------------------------------------------------------------------

async def fetch_market(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    market_id: str,
) -> Optional[dict]:
    """Fetch a single market from the Gamma API. Returns None on failure."""
    async with sem:
        url = f"{_GAMMA_BASE}/markets/{market_id}"
        try:
            async with session.get(url) as resp:
                if resp.status == 404:
                    logger.warning(f"Market {market_id} not found (404)")
                    return None
                resp.raise_for_status()
                return await resp.json()
        except aiohttp.ClientError as exc:
            logger.warning(f"Failed to fetch market {market_id}: {exc}")
            return None


async def fetch_all_markets(market_ids: list[str]) -> dict[str, dict]:
    """
    Fetch all markets concurrently (up to _CONCURRENCY at a time).
    Returns dict of market_id -> market data.
    """
    sem = asyncio.Semaphore(_CONCURRENCY)
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        tasks = {
            mid: asyncio.create_task(fetch_market(session, sem, mid))
            for mid in market_ids
        }
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)

    out: dict[str, dict] = {}
    for mid, result in zip(tasks.keys(), results):
        if isinstance(result, dict):
            out[mid] = result
    return out


# ---------------------------------------------------------------------------
# Step 3 — Enrich positions and compute unrealized P&L
# ---------------------------------------------------------------------------

def enrich_position(position: dict, market: dict) -> dict:
    """
    Merge live market data into a position dict and compute unrealized P&L.
    Returns an enriched dict ready for display.
    """
    # Parse outcome prices — may be a JSON string or list
    raw_prices = market.get("outcomePrices", [])
    if isinstance(raw_prices, str):
        try:
            raw_prices = json.loads(raw_prices)
        except json.JSONDecodeError:
            raw_prices = []

    yes_price = float(raw_prices[0]) if len(raw_prices) > 0 else None
    no_price  = float(raw_prices[1]) if len(raw_prices) > 1 else None

    # Current price of the outcome we hold
    signal_type = position["signal_type"]
    if signal_type == "YES":
        current_price = yes_price
    else:
        current_price = no_price

    # Unrealized P&L
    entry_price = position["entry_price"]
    shares      = position["shares"]
    if current_price is not None:
        unrealized_pnl = round((current_price - entry_price) * shares, 4)
    else:
        unrealized_pnl = None

    # Days held
    opened_at = datetime.fromisoformat(position["opened_at"])
    now       = datetime.now(timezone.utc)
    days_held = round((now - opened_at).total_seconds() / 86_400, 2)

    # End date & needs_review flag
    end_date_raw = market.get("endDate", "")
    needs_review = False
    if end_date_raw:
        try:
            end_dt = datetime.fromisoformat(end_date_raw.replace("Z", "+00:00"))
            needs_review = end_dt < now
        except ValueError:
            pass

    return {
        **position,
        "current_yes_price": yes_price,
        "current_no_price":  no_price,
        "current_price":     current_price,
        "unrealized_pnl":    unrealized_pnl,
        "days_held":         days_held,
        "end_date":          end_date_raw,
        "needs_review":      needs_review,
        "active":            market.get("active", None),
        "closed":            market.get("closed", None),
    }


# ---------------------------------------------------------------------------
# Step 4 — Render report
# ---------------------------------------------------------------------------

def render_report(enriched: list[dict], generated_at: str) -> str:
    """Build the full report string (console + file share the same text)."""
    lines: list[str] = []
    W = 110

    lines.append("=" * W)
    lines.append(f"  PAPER TRADE BACKCHECK REPORT — generated {generated_at}")
    lines.append("=" * W)
    lines.append(
        f"  {'QUESTION':<46} {'SIDE':<4} {'ENTRY':>6} {'CURR':>6} "
        f"{'UNRLZD P&L':>11} {'DAYS':>5} {'END DATE':<22} {'STATUS'}"
    )
    lines.append(f"  {'─'*46} {'─'*4} {'─'*6} {'─'*6} {'─'*11} {'─'*5} {'─'*22} {'─'*12}")

    total_pnl = 0.0
    for p in enriched:
        pnl      = p["unrealized_pnl"]
        pnl_str  = f"${pnl:>+9.4f}" if pnl is not None else "       N/A"
        curr_str = f"{p['current_price']:.3f}" if p["current_price"] is not None else "  N/A"

        if p["needs_review"]:
            status = "⚠ NEEDS REVIEW"
        elif p.get("closed"):
            status = "CLOSED"
        elif not p.get("active"):
            status = "INACTIVE"
        else:
            status = "open"

        lines.append(
            f"  {p['question'][:46]:<46} {p['signal_type']:<4} "
            f"{p['entry_price']:>6.3f} {curr_str:>6} "
            f"{pnl_str:>11} {p['days_held']:>5.2f} "
            f"{p['end_date'][:22]:<22} {status}"
        )
        if pnl is not None:
            total_pnl += pnl

    lines.append("=" * W)
    lines.append(f"  Open positions : {len(enriched)}")
    lines.append(f"  Total unrealized P&L : ${total_pnl:+.4f}")
    needs_review_count = sum(1 for p in enriched if p["needs_review"])
    if needs_review_count:
        lines.append(f"  ⚠  {needs_review_count} position(s) past end_date — manual review needed")
    lines.append("=" * W)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main() -> None:
    logger.remove()
    logger.add(sys.stderr, level="INFO", colorize=False)

    # 1. Load open positions
    positions = load_open_positions(_TRADE_LOG)
    if not positions:
        print("No open positions found in trade log.")
        return
    logger.info(f"Found {len(positions)} open position(s) in trade log.")

    # 2. Fetch live market data
    market_ids = [p["market_id"] for p in positions]
    logger.info(f"Fetching live data for {len(market_ids)} market(s)...")
    markets = await fetch_all_markets(market_ids)
    logger.info(f"Successfully fetched {len(markets)}/{len(market_ids)} markets.")

    # 3. Enrich positions
    enriched: list[dict] = []
    for p in positions:
        mid = p["market_id"]
        market = markets.get(mid)
        if market is None:
            logger.warning(f"No market data for {mid} — skipping.")
            continue
        enriched.append(enrich_position(p, market))

    # Sort: needs_review first, then by unrealized P&L descending
    enriched.sort(key=lambda x: (not x["needs_review"], -(x["unrealized_pnl"] or 0)))

    # 4. Render and output
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    report  = render_report(enriched, now_str)

    print("\n" + report)

    _REPORT_PATH.parent.mkdir(exist_ok=True)
    _REPORT_PATH.write_text(report + "\n")
    logger.info(f"Report saved to {_REPORT_PATH}")


if __name__ == "__main__":
    asyncio.run(main())
