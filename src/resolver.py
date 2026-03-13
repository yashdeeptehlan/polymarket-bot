"""
resolver.py

Finds "stale" markets — markets whose end_date has already passed but are
still active on Polymarket and trading at non-trivial prices.

These represent mispricing opportunities: if resolution is imminent the fair
value should be very close to 0 or 1, so any price between 0.15 and 0.85 is
either a genuine delay in resolution or an actual edge.

Logic:
  1. Call scanner.scan_stale() to get markets with end_date in the last 7 days
  2. Classify each market by yes_price:
       yes_price > 0.85 → likely resolves YES  → BUY YES
       yes_price < 0.15 → likely resolves NO   → BUY NO
       0.15–0.85        → skip (genuinely uncertain, do not trade)
  3. Compute expected_payout = (1.0 - market_price) / market_price
     (the return-on-investment if the outcome resolves as expected)
  4. Sort by days_overdue descending (oldest unresolved first)
  5. Print a formatted table; save nothing to disk (read-only scan)

Usage:
    python -m src.resolver
    python -m src.resolver --days 14   (look back further)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass
from datetime import datetime, timezone

from loguru import logger

from .scanner import MarketScanner

# Thresholds for "likely resolved" classification
_YES_THRESHOLD = 0.85   # yes_price above this → strongly favours YES
_NO_THRESHOLD  = 0.15   # yes_price below this → strongly favours NO


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class StaleSignal:
    market_id:       str
    question:        str
    yes_price:       float
    end_date:        str
    days_overdue:    float   # how many days past end_date
    suggested_side:  str     # "YES" or "NO"
    market_price:    float   # price of the suggested side
    expected_payout: float   # (1 - market_price) / market_price — ROI if correct
    liquidity:       float


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------

def find_stale_signals(markets: list[dict]) -> list[StaleSignal]:
    """
    Given a list of already-expired market dicts (from scan_stale),
    return StaleSignal objects for markets with clear resolution direction.
    Markets with yes_price between _NO_THRESHOLD and _YES_THRESHOLD are skipped.
    """
    now = datetime.now(timezone.utc)
    signals: list[StaleSignal] = []

    for m in markets:
        yes_price = m.get("yes_price")
        if yes_price is None:
            continue

        # Determine which side to signal
        if yes_price > _YES_THRESHOLD:
            side         = "YES"
            market_price = yes_price
        elif yes_price < _NO_THRESHOLD:
            side         = "NO"
            market_price = round(1.0 - yes_price, 6)
        else:
            continue  # genuinely uncertain — skip

        # Days overdue
        end_date_raw = m.get("end_date", "")
        try:
            end_dt = datetime.fromisoformat(end_date_raw.replace("Z", "+00:00"))
            days_overdue = round((now - end_dt).total_seconds() / 86_400, 2)
        except ValueError:
            days_overdue = 0.0

        expected_payout = round((1.0 - market_price) / market_price, 4)

        signals.append(StaleSignal(
            market_id=m["market_id"],
            question=m["question"],
            yes_price=yes_price,
            end_date=end_date_raw,
            days_overdue=days_overdue,
            suggested_side=side,
            market_price=market_price,
            expected_payout=expected_payout,
            liquidity=m.get("liquidity", 0.0),
        ))

    signals.sort(key=lambda s: s.days_overdue, reverse=True)
    return signals


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

def print_stale_report(signals: list[StaleSignal], days_back: int) -> None:
    W = 114
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    print()
    print("=" * W)
    print(f"  STALE MARKET RESOLVER — {now_str}  (window: last {days_back} day(s))")
    print("=" * W)

    if not signals:
        print(f"  No stale signals found.")
        print("=" * W)
        return

    print(
        f"  {'QUESTION':<52} {'SIDE':<4} {'YES':>5} {'PRICE':>6} "
        f"{'ROI':>6} {'OVERDUE':>8} {'LIQUIDITY':>10}"
    )
    print(
        f"  {'─'*52} {'─'*4} {'─'*5} {'─'*6} "
        f"{'─'*6} {'─'*8} {'─'*10}"
    )

    for s in signals:
        print(
            f"  {s.question[:52]:<52} {s.suggested_side:<4} "
            f"{s.yes_price:>5.3f} {s.market_price:>6.3f} "
            f"{s.expected_payout:>5.1%} {s.days_overdue:>7.2f}d "
            f"${s.liquidity:>9,.0f}"
        )

    print("=" * W)
    yes_count = sum(1 for s in signals if s.suggested_side == "YES")
    no_count  = sum(1 for s in signals if s.suggested_side == "NO")
    avg_roi   = sum(s.expected_payout for s in signals) / len(signals)
    print(
        f"  {len(signals)} stale signal(s)  |  "
        f"BUY YES: {yes_count}  BUY NO: {no_count}  |  "
        f"Avg ROI if correct: {avg_roi:.1%}"
    )
    print("=" * W)
    print()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main(days_back: int = 7) -> list[StaleSignal]:
    logger.remove()
    logger.add(sys.stderr, level="INFO", colorize=False)

    scanner = MarketScanner()
    try:
        markets = await scanner.scan_stale(days_back=days_back)
    finally:
        await scanner.close()

    signals = find_stale_signals(markets)
    print_stale_report(signals, days_back)
    return signals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Find stale Polymarket markets")
    parser.add_argument(
        "--days", type=int, default=7,
        help="How many days back to look for expired markets (default: 7)"
    )
    args = parser.parse_args()
    asyncio.run(main(days_back=args.days))
