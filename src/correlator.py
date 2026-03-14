"""
correlator.py

Finds mathematically inconsistent market pairs on the same asset and date.

Monotonicity constraints that must hold:
  P(asset ABOVE T1) >= P(asset ABOVE T2)   if T1 < T2
  P(asset BELOW T1) <= P(asset BELOW T2)   if T1 < T2

Any violation means at least one market is mispriced.

Step 1 — For each active market, parse:
  - asset     (BTC / ETH / XRP / SOL / etc.)
  - threshold ($dollar target from question text)
  - direction (above / below)
  - date_key  (YYYY-MM-DD of end_date)

Step 2 — Group by (asset, direction, date_key).
  Groups whose date_keys differ by <= SAME_DATE_TOLERANCE_DAYS are merged,
  since markets on the same event sometimes carry slightly different end times.

Step 3 — Within each group, sort by threshold ascending and check
  monotonicity. Each violating pair becomes a CorrelationSignal.

Step 4 — Print results sorted by inconsistency_size descending.

Usage:
    python -m src.correlator
"""

from __future__ import annotations

import asyncio
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from loguru import logger

from .scanner import MarketScanner
from .signals import _ASSET_PATTERNS, _DOLLAR_RE, _UPWARD_RE, _DOWNWARD_RE

# Groups whose date_keys are within this many days are merged
SAME_DATE_TOLERANCE_DAYS = 2

# Minimum inconsistency to surface (filters sub-cent noise)
MIN_INCONSISTENCY = 0.02

# Minimum combined liquidity
MIN_COMBINED_LIQUIDITY = 1_000.0


# ---------------------------------------------------------------------------
# Parsing helpers (adapted from SignalEngine static methods)
# ---------------------------------------------------------------------------

def _detect_asset(question: str) -> Optional[str]:
    for pattern, asset in _ASSET_PATTERNS:
        if pattern.search(question):
            return asset
    return None


def _parse_threshold(question: str) -> Optional[float]:
    """Extract the first dollar amount from a question string."""
    m = _DOLLAR_RE.search(question)
    if not m:
        return None
    raw   = m.group(1).replace(",", "")
    value = float(raw)
    if m.group(2) and m.group(2).lower() == "k" and value < 10_000:
        value *= 1_000
    return value


def _parse_direction(question: str) -> Optional[str]:
    """Return 'above' or 'below', or None if indeterminate."""
    is_up   = bool(_UPWARD_RE.search(question))
    is_down = bool(_DOWNWARD_RE.search(question))
    if is_up and not is_down:
        return "above"
    if is_down and not is_up:
        return "below"
    return None


def _date_key(end_date: str) -> Optional[str]:
    """Return YYYY-MM-DD string from an ISO end_date, or None on failure."""
    try:
        dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d")
    except (ValueError, AttributeError):
        return None


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class MarketEntry:
    """A parsed, indexable market record."""
    market_id:  str
    question:   str
    yes_price:  float
    liquidity:  float
    threshold:  float     # the dollar target parsed from the question
    asset:      str
    direction:  str       # "above" or "below"
    date_key:   str       # YYYY-MM-DD


@dataclass
class CorrelationSignal:
    asset:              str
    direction:          str
    date_key:           str
    market_lo:          MarketEntry   # lower threshold
    market_hi:          MarketEntry   # higher threshold
    inconsistency_size: float         # magnitude of the impossible price gap
    underpriced:        MarketEntry   # market whose YES price should be higher
    overpriced:         MarketEntry   # market whose YES price should be lower
    suggested_buy:      str           # question of the underpriced market (truncated)
    combined_liquidity: float

    @staticmethod
    def _fmt_threshold(t: float) -> str:
        if t >= 1_000:
            return f"${t:,.0f}"
        return f"${t:,.2f}"

    def pretty(self) -> str:
        lo, hi = self.market_lo, self.market_hi
        lo_t   = self._fmt_threshold(lo.threshold)
        hi_t   = self._fmt_threshold(hi.threshold)
        verb   = "above" if self.direction == "above" else "below"
        return (
            f"\n{'─'*80}\n"
            f"  Asset   : {self.asset}  |  Direction: {self.direction}  "
            f"|  Date: {self.date_key}\n"
            f"  LO {lo_t} → YES {lo.yes_price:.3f}   {lo.question[:62]}\n"
            f"  HI {hi_t} → YES {hi.yes_price:.3f}   {hi.question[:62]}\n"
            f"  Gap     : {self.inconsistency_size:+.3f}  "
            f"(P({verb} HI) > P({verb} LO) by {self.inconsistency_size:.3f} — impossible)\n"
            f"  BUY     : {self.underpriced.question[:70]}\n"
            f"  AVOID   : {self.overpriced.question[:70]}\n"
            f"  Liq     : ${self.combined_liquidity:,.0f}"
        )


# ---------------------------------------------------------------------------
# Step 1 — Parse markets
# ---------------------------------------------------------------------------

def _parse_entries(markets: list[dict]) -> list[MarketEntry]:
    """Extract parseable MarketEntry objects from raw market dicts."""
    entries: list[MarketEntry] = []
    for m in markets:
        yes_price = m.get("yes_price")
        if yes_price is None:
            continue

        question  = m.get("question", "")
        asset     = _detect_asset(question)
        if asset is None:
            continue

        threshold = _parse_threshold(question)
        if threshold is None:
            continue

        direction = _parse_direction(question)
        if direction is None:
            continue

        dk = _date_key(m.get("end_date", ""))
        if dk is None:
            continue

        entries.append(MarketEntry(
            market_id=m["market_id"],
            question=question,
            yes_price=yes_price,
            liquidity=float(m.get("liquidity") or 0),
            threshold=threshold,
            asset=asset,
            direction=direction,
            date_key=dk,
        ))

    logger.info(f"[correlator] Parsed {len(entries)} asset-priced markets")
    return entries


# ---------------------------------------------------------------------------
# Step 2 — Group with date tolerance
# ---------------------------------------------------------------------------

def _group_entries(
    entries: list[MarketEntry],
) -> dict[tuple[str, str, str], list[MarketEntry]]:
    """
    Group by (asset, direction, date_key).
    Then merge groups whose date_keys (for the same asset+direction) are
    within SAME_DATE_TOLERANCE_DAYS of each other, using the earliest
    date_key as the canonical key.
    """
    raw: dict[tuple[str, str, str], list[MarketEntry]] = defaultdict(list)
    for e in entries:
        raw[(e.asset, e.direction, e.date_key)].append(e)

    # Merge nearby date groups: for each (asset, direction), sort date_keys
    # and union-find adjacent ones within tolerance.
    merged: dict[tuple[str, str, str], list[MarketEntry]] = defaultdict(list)

    # Collect unique (asset, direction) pairs and their date_keys
    ad_dates: dict[tuple[str, str], list[str]] = defaultdict(list)
    for asset, direction, dk in raw:
        ad_dates[(asset, direction)].append(dk)

    for (asset, direction), date_keys in ad_dates.items():
        date_keys.sort()
        # Build groups: consecutive dates within tolerance share a group
        group_leader: list[str] = []  # canonical date_key for each cluster
        clusters: list[list[str]] = []
        for dk in date_keys:
            dt = datetime.strptime(dk, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            placed = False
            for i, leader in enumerate(group_leader):
                leader_dt = datetime.strptime(leader, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                if abs((dt - leader_dt).days) <= SAME_DATE_TOLERANCE_DAYS:
                    clusters[i].append(dk)
                    placed = True
                    break
            if not placed:
                group_leader.append(dk)
                clusters.append([dk])

        for cluster in clusters:
            canonical = min(cluster)  # earliest date = canonical key
            canon_key = (asset, direction, canonical)
            for dk in cluster:
                merged[canon_key].extend(raw[(asset, direction, dk)])

    return dict(merged)


# ---------------------------------------------------------------------------
# Step 3 — Detect violations
# ---------------------------------------------------------------------------

def _detect_violations(
    groups: dict[tuple[str, str, str], list[MarketEntry]],
) -> list[CorrelationSignal]:
    """
    Within each group, sort by threshold ascending and check monotonicity.
    For 'above': YES prices should be non-increasing with threshold.
    For 'below': YES prices should be non-decreasing with threshold.
    Each violating adjacent pair → one CorrelationSignal.
    """
    signals: list[CorrelationSignal] = []

    for (asset, direction, date_key), members in groups.items():
        if len(members) < 2:
            continue

        # Sort by threshold
        members.sort(key=lambda e: e.threshold)

        for i in range(len(members) - 1):
            lo = members[i]      # lower threshold
            hi = members[i + 1]  # higher threshold

            if direction == "above":
                # P(above lo_threshold) should be >= P(above hi_threshold)
                # Violation: lo.yes_price < hi.yes_price
                if hi.yes_price > lo.yes_price:
                    gap        = round(hi.yes_price - lo.yes_price, 4)
                    underpriced = lo   # lower threshold, lower price → should be higher
                    overpriced  = hi   # higher threshold, higher price → impossible
                else:
                    continue

            else:  # "below"
                # P(below lo_threshold) should be <= P(below hi_threshold)
                # Violation: lo.yes_price > hi.yes_price
                if lo.yes_price > hi.yes_price:
                    gap        = round(lo.yes_price - hi.yes_price, 4)
                    overpriced  = lo   # lower threshold, higher price → should be lower
                    underpriced = hi   # higher threshold, lower price → should be higher
                else:
                    continue

            if gap < MIN_INCONSISTENCY:
                continue

            combined_liq = lo.liquidity + hi.liquidity
            if combined_liq < MIN_COMBINED_LIQUIDITY:
                continue

            signals.append(CorrelationSignal(
                asset=asset,
                direction=direction,
                date_key=date_key,
                market_lo=lo,
                market_hi=hi,
                inconsistency_size=gap,
                underpriced=underpriced,
                overpriced=overpriced,
                suggested_buy=underpriced.question,
                combined_liquidity=combined_liq,
            ))

    signals.sort(key=lambda s: s.inconsistency_size, reverse=True)
    return signals


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

def print_correlation_report(
    signals: list[CorrelationSignal],
    n_markets: int,
    n_entries: int,
    n_groups: int,
) -> None:
    W = 80
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    print()
    print("=" * W)
    print(f"  MARKET CORRELATION REPORT — {now_str}")
    print("=" * W)
    print(
        f"  {n_markets} markets scanned  →  {n_entries} asset-priced  "
        f"→  {n_groups} comparison group(s)"
    )
    print("─" * W)

    if not signals:
        print("  No monotonicity violations found.")
        print("=" * W)
        print()
        return

    print(f"  {len(signals)} inconsistency pair(s) found:\n")
    for s in signals:
        print(s.pretty())

    print()
    print("=" * W)
    print(
        f"  Total pairs: {len(signals)}  |  "
        f"Largest gap: {signals[0].inconsistency_size:+.3f}  |  "
        f"Assets: {', '.join(sorted({s.asset for s in signals}))}"
    )
    print("=" * W)
    print()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> list[CorrelationSignal]:
    logger.remove()
    logger.add(sys.stderr, level="INFO", colorize=False)

    scanner = MarketScanner()
    try:
        markets = await scanner.scan()
    finally:
        await scanner.close()

    entries = _parse_entries(markets)
    groups  = _group_entries(entries)
    signals = _detect_violations(groups)

    print_correlation_report(signals, len(markets), len(entries), len(groups))
    return signals


if __name__ == "__main__":
    asyncio.run(main())
