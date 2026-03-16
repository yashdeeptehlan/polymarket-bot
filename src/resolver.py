"""
resolver.py

Finds "stale" markets — markets whose end_date has already passed but are
still active on Polymarket and trading at non-trivial prices.

Filters applied (in order):
  1. yes_price >= 0.01 and <= 0.99  (skip fully-settled markets at 0/1)
  2. Not a sports market             (same keyword filter as signals.py)
  3. No DATE_MISMATCH                (question mentions a future date later
                                     than end_date → check-in market, skip)
  4. ROI > 5%                        (yes_price or no_price far enough from 1)
  5. Liquidity > $1,000
  6. yes_price outside [0.15, 0.85]  (must have clear directional signal)

Usage:
    python -m src.resolver
    python -m src.resolver --days 14   (look back further)
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from loguru import logger

from .scanner import MarketScanner
from .signals import _SPORTS_RE

# Signal thresholds
_YES_THRESHOLD   = 0.85    # yes_price above this → BUY YES
_NO_THRESHOLD    = 0.15    # yes_price below this → BUY NO
_SETTLED_THRESH  = 0.01    # skip if price < 0.01 or > 0.99 (fully settled)
_MIN_ROI         = 0.05    # minimum (1 - price) / price
_MIN_LIQUIDITY   = 1_000.0

# Date parsing for mismatch detection
_MONTH_NAMES = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}
# Matches "April 30", "March 2026", "April 30, 2026", etc.
_DATE_RE = re.compile(
    r"\b(january|february|march|april|may|june|july|august|"
    r"september|october|november|december)\b"
    r"(?:\s+(\d{1,2}))?"      # optional day
    r"(?:,?\s+(\d{4}))?",     # optional year
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class StaleSignal:
    market_id:       str
    question:        str
    yes_price:       float
    end_date:        str
    days_overdue:    float    # days past end_date
    suggested_side:  str      # "YES" or "NO"
    market_price:    float    # price of the suggested side
    expected_payout: float    # (1 - market_price) / market_price — ROI if correct
    liquidity:       float


# ---------------------------------------------------------------------------
# Filter helpers
# ---------------------------------------------------------------------------

def _is_settled(yes_price: float) -> bool:
    """True if the market is essentially fully settled (price at 0 or 1)."""
    return yes_price < _SETTLED_THRESH or yes_price > (1.0 - _SETTLED_THRESH)


def _is_sports(question: str) -> bool:
    return bool(_SPORTS_RE.search(question))


def _has_date_mismatch(question: str, end_dt: datetime, now: datetime) -> bool:
    """
    Returns True if the question mentions a date that is strictly AFTER
    the market's end_date. This indicates an intermediate check-in market
    (e.g. end_date is today but question says "by April 30").

    Year inference: if no year is given, assume current year; if the inferred
    month is before the current month, roll over to next year.
    Day: if no day given, use last day of that month (monthrange); else cap
    to last day of month (fixes Feb 30 and end-of-month accuracy).
    """
    for m in _DATE_RE.finditer(question):
        month_num = _MONTH_NAMES[m.group(1).lower()]
        if m.group(3):
            year = int(m.group(3))
        else:
            year = now.year
            if month_num < now.month:
                year += 1  # mention must be next year
        last_day = calendar.monthrange(year, month_num)[1]
        day = int(m.group(2)) if m.group(2) else last_day
        try:
            day = min(day, last_day)  # cap to last day of month
            mention_dt = datetime(year, month_num, day, tzinfo=timezone.utc)
            if mention_dt > end_dt:
                return True
        except ValueError:
            pass
    return False


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------

def find_stale_signals(markets: list[dict]) -> tuple[list[StaleSignal], dict]:
    """
    Apply all filters and return (signals, skip_counts) where skip_counts
    is a breakdown of how many markets were dropped at each stage.
    """
    now = datetime.now(timezone.utc)
    signals: list[StaleSignal] = []
    skips = {
        "settled":       0,
        "sports":        0,
        "date_mismatch": 0,
        "low_roi":       0,
        "low_liquidity": 0,
        "uncertain":     0,
    }

    for m in markets:
        yes_price = m.get("yes_price")
        if yes_price is None:
            continue
        liquidity = m.get("liquidity", 0.0)
        question  = m.get("question", "")

        # 1. Skip fully settled (price at 0.000 or 1.000)
        if _is_settled(yes_price):
            skips["settled"] += 1
            continue

        # 2. Skip sports
        if _is_sports(question):
            skips["sports"] += 1
            continue

        # 3. Date mismatch — check-in market, not final resolution
        end_date_raw = m.get("end_date", "")
        end_dt: Optional[datetime] = None
        days_overdue = 0.0
        try:
            end_dt = datetime.fromisoformat(end_date_raw.replace("Z", "+00:00"))
            days_overdue = round((now - end_dt).total_seconds() / 86_400, 2)
        except ValueError:
            pass

        if end_dt and _has_date_mismatch(question, end_dt, now):
            skips["date_mismatch"] += 1
            logger.debug(f"[resolver] DATE_MISMATCH skipped: {question[:60]}")
            continue

        # 4. Liquidity gate
        if liquidity < _MIN_LIQUIDITY:
            skips["low_liquidity"] += 1
            continue

        # 5. Direction — must be outside uncertain zone
        if yes_price > _YES_THRESHOLD:
            side         = "YES"
            market_price = yes_price
        elif yes_price < _NO_THRESHOLD:
            side         = "NO"
            market_price = round(1.0 - yes_price, 6)
        else:
            skips["uncertain"] += 1
            continue

        # 6. ROI gate
        expected_payout = round((1.0 - market_price) / market_price, 4)
        if expected_payout < _MIN_ROI:
            skips["low_roi"] += 1
            continue

        signals.append(StaleSignal(
            market_id=m["market_id"],
            question=question,
            yes_price=yes_price,
            end_date=end_date_raw,
            days_overdue=days_overdue,
            suggested_side=side,
            market_price=market_price,
            expected_payout=expected_payout,
            liquidity=liquidity,
        ))

    signals.sort(key=lambda s: s.days_overdue, reverse=True)
    return signals, skips


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

def print_stale_report(
    signals: list[StaleSignal],
    skips: dict,
    total_scanned: int,
    days_back: int,
) -> None:
    W = 114
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    print()
    print("=" * W)
    print(f"  STALE MARKET RESOLVER — {now_str}  (window: last {days_back} day(s))")
    print("=" * W)
    print(
        f"  Scanned {total_scanned} expired markets  |  "
        f"settled={skips['settled']}  sports={skips['sports']}  "
        f"date_mismatch={skips['date_mismatch']}  "
        f"low_roi={skips['low_roi']}  low_liq={skips['low_liquidity']}  "
        f"uncertain={skips['uncertain']}"
    )
    print("─" * W)

    if not signals:
        print("  No stale signals passed all filters.")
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
        f"  {len(signals)} signal(s) passed  |  "
        f"BUY YES: {yes_count}  BUY NO: {no_count}  |  "
        f"Avg ROI: {avg_roi:.1%}"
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

    signals, skips = find_stale_signals(markets)
    print_stale_report(signals, skips, len(markets), days_back)
    return signals


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Find stale Polymarket markets")
    parser.add_argument(
        "--days", type=int, default=7,
        help="How many days back to look for expired markets (default: 7)"
    )
    args = parser.parse_args()
    asyncio.run(main(days_back=args.days))
