"""
backcheck.py

Reviews all currently open paper-trade positions by:
  1. Reading logs/paper_trades.jsonl to find unclosed positions
  2. Fetching each market's current yes_price and end_date from the Gamma API
  3. Computing P&L using the same shares-based formula as PaperTrader
  4. Classifying positions into three buckets:
       OPEN          — actively trading, price not near resolution
       LIKELY RESOLVED — yes_price >= 0.99 (YES win / NO loss)
                        or yes_price <= 0.01 (NO win / YES loss)
                        or market already closed on Polymarket
       NEEDS REVIEW  — end_date has passed but price not at extremes
  5. Printing a formatted report split by bucket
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

from .paths import get_data_dir

_GAMMA_BASE            = "https://gamma-api.polymarket.com"
_TRADE_LOG             = get_data_dir() / "paper_trades.jsonl"
_REPORT_PATH           = get_data_dir() / "portfolio_report.txt"
_TIMEOUT               = aiohttp.ClientTimeout(total=15)
_CONCURRENCY           = 10    # max parallel market fetches
_RESOLVED_YES_THRESH   = 0.99  # treat as resolved YES win/NO loss
_RESOLVED_NO_THRESH    = 0.01  # treat as resolved NO win/YES loss


# ---------------------------------------------------------------------------
# Step 1 — Reconstruct open positions from JSONL
# ---------------------------------------------------------------------------

def load_open_positions(path: Path) -> list[dict]:
    """
    Replay the trade log: track every open, remove every close.
    Duplicate open events for the same market_id are collapsed to the last one
    (the duplicate guard in bot.py should prevent this, but handle defensively).
    Returns a list of open-position dicts from event=open records.
    """
    if not path.exists():
        logger.warning(f"Trade log not found: {path}")
        return []

    opened: dict[str, dict] = {}
    open_counts: dict[str, int] = {}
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
                open_counts[mid] = open_counts.get(mid, 0) + 1
            elif record.get("event") == "close":
                opened.pop(mid, None)
                open_counts.pop(mid, None)

    dupes = {mid: n for mid, n in open_counts.items() if n > 1}
    if dupes:
        logger.warning(
            f"{len(dupes)} market(s) have duplicate open events "
            f"(duplicate guard missed): {list(dupes.keys())}"
        )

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
# Step 3 — Enrich positions and compute P&L
# ---------------------------------------------------------------------------

def _classify(signal_type: str, yes_price: Optional[float], market_closed: bool) -> str:
    """
    Returns a resolution label or empty string if still open.
      "WIN"    — our outcome resolved in our favour
      "LOSS"   — our outcome resolved against us
      "CLOSED" — market closed/inactive but price not at an extreme
      ""       — still actively trading

    WIN/LOSS take priority over CLOSED so that inactive markets with a
    definitive price (e.g. active=False, closed=False, yes_price=0.99)
    show the correct outcome rather than a generic "CLOSED".
    """
    if yes_price is not None:
        if signal_type == "YES":
            if yes_price >= _RESOLVED_YES_THRESH:
                return "WIN"
            if yes_price <= _RESOLVED_NO_THRESH:
                return "LOSS"
        else:  # NO
            if yes_price <= _RESOLVED_NO_THRESH:
                return "WIN"
            if yes_price >= _RESOLVED_YES_THRESH:
                return "LOSS"
    if market_closed:
        return "CLOSED"
    return ""


def enrich_position(position: dict, market: dict) -> dict:
    """
    Merge live market data into a position dict and compute P&L.
    Adds 'resolution' field: WIN | LOSS | CLOSED | "" (open).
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

    signal_type   = position["signal_type"]
    # Market is considered closed if explicitly closed OR no longer active
    market_closed = bool(market.get("closed")) or not bool(market.get("active", True))

    current_price = yes_price if signal_type == "YES" else no_price

    entry_price = position["entry_price"]
    shares      = position["shares"]
    pnl = round((current_price - entry_price) * shares, 4) if current_price is not None else None

    opened_at = datetime.fromisoformat(position["opened_at"])
    now       = datetime.now(timezone.utc)
    days_held = round((now - opened_at).total_seconds() / 86_400, 2)

    end_date_raw  = market.get("endDate", "")
    past_end_date = False
    if end_date_raw:
        try:
            end_dt = datetime.fromisoformat(end_date_raw.replace("Z", "+00:00"))
            past_end_date = end_dt < now
        except ValueError:
            pass

    resolution = _classify(signal_type, yes_price, market_closed)

    return {
        **position,
        "current_yes_price": yes_price,
        "current_no_price":  no_price,
        "current_price":     current_price,
        "pnl":               pnl,
        "days_held":         days_held,
        "end_date":          end_date_raw,
        "past_end_date":     past_end_date,
        "active":            market.get("active"),
        "closed":            market_closed,
        "resolution":        resolution,
    }


# ---------------------------------------------------------------------------
# Step 4 — Render report
# ---------------------------------------------------------------------------

_HDR = (
    f"  {'QUESTION':<46} {'SIDE':<4} {'ENTRY':>6} {'CURR':>6} "
    f"{'P&L':>11} {'DAYS':>5} {'END DATE':<22} STATUS"
)
_SEP = f"  {'─'*46} {'─'*4} {'─'*6} {'─'*6} {'─'*11} {'─'*5} {'─'*22} {'─'*14}"


def _row(p: dict, status_override: str = "") -> str:
    pnl     = p["pnl"]
    pnl_str = f"${pnl:>+9.4f}" if pnl is not None else "       N/A"
    curr_str = f"{p['current_price']:.3f}" if p["current_price"] is not None else "  N/A"
    status = status_override or ("⚠ PAST END DATE" if p["past_end_date"] else "open")
    return (
        f"  {p['question'][:46]:<46} {p['signal_type']:<4} "
        f"{p['entry_price']:>6.3f} {curr_str:>6} "
        f"{pnl_str:>11} {p['days_held']:>5.2f} "
        f"{p['end_date'][:22]:<22} {status}"
    )


def render_report(enriched: list[dict], generated_at: str) -> str:
    W = 116

    open_pos      = [p for p in enriched if not p["resolution"] and not p["past_end_date"]]
    past_end_open = [p for p in enriched if not p["resolution"] and p["past_end_date"]]
    errors        = [p for p in enriched if p["resolution"] == "ERROR"]
    resolved      = [p for p in enriched if p["resolution"] and p["resolution"] != "ERROR"]

    # Sort each bucket by P&L descending
    for bucket in (open_pos, past_end_open, resolved):
        bucket.sort(key=lambda x: -(x["pnl"] or 0))

    lines: list[str] = []
    lines.append("=" * W)
    lines.append(f"  PAPER TRADE BACKCHECK REPORT — generated {generated_at}")
    lines.append("=" * W)

    # ── OPEN ──────────────────────────────────────────────────────────────
    lines.append(f"\n  ── OPEN POSITIONS ({len(open_pos)}) " + "─" * (W - 24 - len(str(len(open_pos)))))
    if open_pos:
        lines.append(_HDR)
        lines.append(_SEP)
        for p in open_pos:
            lines.append(_row(p))
        unrealized = sum(p["pnl"] for p in open_pos if p["pnl"] is not None)
        lines.append(f"\n  Unrealized P&L (open only): ${unrealized:+.4f}")
    else:
        lines.append("  (none)")

    # ── PAST END DATE ──────────────────────────────────────────────────────
    if past_end_open:
        lines.append(f"\n  ── PAST END DATE — NEEDS REVIEW ({len(past_end_open)}) " + "─" * max(0, W - 40 - len(str(len(past_end_open)))))
        lines.append(_HDR)
        lines.append(_SEP)
        for p in past_end_open:
            lines.append(_row(p, "⚠ PAST END DATE"))

    # ── LIKELY RESOLVED ───────────────────────────────────────────────────
    lines.append(f"\n  ── LIKELY RESOLVED / CLOSED ({len(resolved)}) " + "─" * max(0, W - 34 - len(str(len(resolved)))))
    if resolved:
        lines.append(_HDR)
        lines.append(_SEP)
        for p in resolved:
            status = p["resolution"]
            lines.append(_row(p, status))
        realized = sum(p["pnl"] for p in resolved if p["pnl"] is not None)
        lines.append(f"\n  Estimated realized P&L (resolved): ${realized:+.4f}")
    else:
        lines.append("  (none)")

    # ── FETCH ERRORS ──────────────────────────────────────────────────────
    if errors:
        lines.append(f"\n  ── FETCH ERRORS ({len(errors)}) — market data unavailable " + "─" * max(0, W - 50 - len(str(len(errors)))))
        lines.append(_HDR)
        lines.append(_SEP)
        for p in errors:
            lines.append(_row(p, "⚠ FETCH ERROR"))

    # ── SUMMARY ───────────────────────────────────────────────────────────
    lines.append("\n" + "=" * W)
    total = sum(p["pnl"] for p in enriched if p["pnl"] is not None)
    open_pnl     = sum(p["pnl"] for p in open_pos      if p["pnl"] is not None)
    resolved_pnl = sum(p["pnl"] for p in resolved       if p["pnl"] is not None)
    past_pnl     = sum(p["pnl"] for p in past_end_open  if p["pnl"] is not None)
    lines.append(f"  Positions tracked : {len(enriched)}  "
                 f"(open: {len(open_pos)}  resolved: {len(resolved)}  "
                 f"needs-review: {len(past_end_open)}  errors: {len(errors)})")
    lines.append(f"  Open unrealized   : ${open_pnl:+.4f}")
    if past_end_open:
        lines.append(f"  Needs-review P&L  : ${past_pnl:+.4f}")
    lines.append(f"  Est. realized     : ${resolved_pnl:+.4f}")
    lines.append(f"  Combined total    : ${total:+.4f}")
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

    # 3. Enrich positions (never silently drop — show ERROR row if fetch failed)
    enriched: list[dict] = []
    for p in positions:
        mid = p["market_id"]
        market = markets.get(mid)
        if market is None:
            logger.warning(f"No market data for {mid} — showing ERROR row.")
            try:
                opened_at = datetime.fromisoformat(p["opened_at"])
                days_held = round(
                    (datetime.now(timezone.utc) - opened_at).total_seconds() / 86_400, 2
                )
            except (KeyError, ValueError):
                days_held = 0.0
            enriched.append({
                **p,
                "current_yes_price": None,
                "current_no_price":  None,
                "current_price":     None,
                "pnl":               None,
                "days_held":         days_held,
                "end_date":          "",
                "past_end_date":     False,
                "active":            None,
                "closed":            None,
                "resolution":        "ERROR",
            })
            continue
        enriched.append(enrich_position(p, market))

    # 4. Render and output
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    report  = render_report(enriched, now_str)

    print("\n" + report)

    _REPORT_PATH.parent.mkdir(exist_ok=True)
    _REPORT_PATH.write_text(report + "\n")
    logger.info(f"Report saved to {_REPORT_PATH}")


if __name__ == "__main__":
    asyncio.run(main())
