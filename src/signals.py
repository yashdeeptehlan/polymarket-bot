"""
signals.py

Evaluates candidate markets (from scanner.py) and generates trade signals.

Strategy — mean-reversion on binary markets:
  Markets near 0.5 are expected to have the least informational edge baked in.
  When a yes_price drifts into 0.35–0.48 or 0.52–0.65, it may indicate a
  temporary liquidity imbalance rather than genuine information. We flag these
  as potential mispricings and recommend buying the underpriced side.

Filters applied (in order):
  1. Time filter  — resolves in 3–30 days
  2. Liquidity    — >= $1,000
  3. Price bounds — yes_price in (0.05, 0.95); ignore near-resolved markets
  4. Edge zones   — yes_price in [0.35, 0.48] → BUY YES
                    yes_price in [0.52, 0.65] → BUY NO

Entry point: SignalEngine.evaluate_all(markets) -> list[Signal]
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum

from loguru import logger


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

class SignalType(str, Enum):
    YES = "YES"
    NO = "NO"


@dataclass
class Signal:
    market_id: str
    question: str
    signal_type: SignalType    # which outcome to buy
    market_price: float        # current price of the flagged outcome (0–1)
    edge: float                # distance from 0.5 midpoint (always positive)
    recommended_size: float    # USDC
    reason: str                # human-readable explanation

    def pretty(self) -> str:
        bar = "█" * int(self.market_price * 20)
        return (
            f"\n{'─' * 64}\n"
            f"  BUY {self.signal_type.value:<3}  |  ${self.recommended_size:.0f} USDC\n"
            f"  Market : {self.question[:60]}\n"
            f"  Price  : {self.market_price:.3f}  [{bar:<20}]\n"
            f"  Edge   : {self.edge:+.3f}  (distance from fair 0.500)\n"
            f"  Reason : {self.reason}\n"
            f"  ID     : {self.market_id}"
        )


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

# Time window for market resolution (days)
_MIN_DAYS = int(os.getenv("SIGNAL_MIN_DAYS", 3))
_MAX_DAYS = int(os.getenv("SIGNAL_MAX_DAYS", 30))

# Price bounds — ignore near-resolved markets
_PRICE_MIN = 0.05
_PRICE_MAX = 0.95

# Edge zones — flag markets where yes_price has drifted from 0.5
_YES_BUY_LO = 0.35   # yes_price in [0.35, 0.48] → buy YES (underpriced)
_YES_BUY_HI = 0.48
_NO_BUY_LO  = 0.52   # yes_price in [0.52, 0.65] → buy NO  (yes overpriced)
_NO_BUY_HI  = 0.65

_FLAT_SIZE = 5.0      # paper-trade size in USDC (overridable via env)


class SignalEngine:
    def __init__(self):
        self.min_liquidity = float(os.getenv("SIGNAL_MIN_LIQUIDITY", 1_000))
        self.recommended_size = float(os.getenv("SIGNAL_SIZE", _FLAT_SIZE))
        self._now = lambda: datetime.now(timezone.utc)  # injectable for tests

    # ------------------------------------------------------------------
    # Filters
    # ------------------------------------------------------------------

    def _check_time(self, end_date: str) -> str | None:
        """Return rejection reason or None if OK."""
        if not end_date:
            return "missing end_date"
        try:
            # Handle both 'Z' suffix and '+00:00' offset
            end_dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
        except ValueError:
            return f"unparseable end_date: {end_date!r}"
        now = self._now()
        days_left = (end_dt - now).total_seconds() / 86_400
        if days_left < _MIN_DAYS:
            return f"resolves too soon ({days_left:.1f}d)"
        if days_left > _MAX_DAYS:
            return f"resolves too far out ({days_left:.1f}d)"
        return None

    def _check_liquidity(self, liquidity: float) -> str | None:
        if liquidity < self.min_liquidity:
            return f"liquidity ${liquidity:,.0f} < ${self.min_liquidity:,.0f}"
        return None

    def _check_price_bounds(self, yes_price: float) -> str | None:
        if yes_price is None:
            return "missing yes_price"
        if yes_price < _PRICE_MIN or yes_price > _PRICE_MAX:
            return f"yes_price {yes_price:.3f} outside ({_PRICE_MIN}, {_PRICE_MAX})"
        return None

    # ------------------------------------------------------------------
    # Edge detection
    # ------------------------------------------------------------------

    def _detect_edge(self, yes_price: float) -> Signal | None:
        """
        Return a partially-built Signal dict if an edge zone is hit, else None.
        Only market_price, signal_type, edge, and reason are set here;
        the caller fills in the rest.
        """
        if _YES_BUY_LO <= yes_price <= _YES_BUY_HI:
            edge = 0.5 - yes_price  # how far below fair value
            return _EdgeHit(
                signal_type=SignalType.YES,
                market_price=yes_price,
                edge=round(edge, 4),
                reason=(
                    f"YES price {yes_price:.3f} is {edge:.3f} below fair value 0.500 "
                    f"— potential underpricing, buying YES"
                ),
            )

        no_price = round(1.0 - yes_price, 6)
        if _NO_BUY_LO <= yes_price <= _NO_BUY_HI:
            edge = yes_price - 0.5  # how far above fair value (YES overpriced)
            return _EdgeHit(
                signal_type=SignalType.NO,
                market_price=no_price,
                edge=round(edge, 4),
                reason=(
                    f"YES price {yes_price:.3f} is {edge:.3f} above fair value 0.500 "
                    f"— YES overpriced, buying NO at {no_price:.3f}"
                ),
            )

        return None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def evaluate(self, market: dict) -> Signal | None:
        """
        Evaluate a single market dict (as returned by MarketScanner.scan()).
        Returns a Signal if all filters pass and an edge zone is hit, else None.
        """
        yes_price = market.get("yes_price")
        liquidity = float(market.get("liquidity") or 0)
        end_date  = market.get("end_date", "")

        for rejection in (
            self._check_time(end_date),
            self._check_liquidity(liquidity),
            self._check_price_bounds(yes_price),
        ):
            if rejection:
                logger.debug(f"[{market.get('market_id')}] skip — {rejection}")
                return None

        hit = self._detect_edge(yes_price)
        if hit is None:
            return None

        return Signal(
            market_id=str(market["market_id"]),
            question=market.get("question", ""),
            signal_type=hit.signal_type,
            market_price=hit.market_price,
            edge=hit.edge,
            recommended_size=self.recommended_size,
            reason=hit.reason,
        )

    def evaluate_all(self, markets: list[dict]) -> list[Signal]:
        """
        Run evaluate() over the full market list and return only actionable signals,
        sorted by edge descending (strongest opportunity first).
        """
        signals: list[Signal] = []

        for market in markets:
            try:
                signal = self.evaluate(market)
                if signal:
                    signals.append(signal)
            except Exception as exc:
                logger.warning(
                    f"Signal error for market {market.get('market_id')}: {exc}"
                )

        signals.sort(key=lambda s: s.edge, reverse=True)

        logger.info(
            f"SignalEngine: {len(markets)} markets evaluated → "
            f"{len(signals)} signals generated"
        )
        return signals

    @staticmethod
    def print_signals(signals: list[Signal]) -> None:
        """Pretty-print all signals to console."""
        if not signals:
            logger.info("No signals this cycle.")
            return
        print(f"\n{'═' * 64}")
        print(f"  {len(signals)} SIGNAL(S) — sorted by edge")
        print(f"{'═' * 64}")
        for s in signals:
            print(s.pretty())
        print(f"\n{'═' * 64}\n")


# ---------------------------------------------------------------------------
# Internal helper (not exported)
# ---------------------------------------------------------------------------

@dataclass
class _EdgeHit:
    """Intermediate result from _detect_edge — not part of the public API."""
    signal_type: SignalType
    market_price: float
    edge: float
    reason: str
