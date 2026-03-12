"""
signals.py

Evaluates candidate markets (from scanner.py) and generates trade signals.

Strategy — follow the favored side in high-liquidity markets:
  Take the top markets by liquidity (>= $5,000) and signal the clearly
  favored outcome. A market at 0.70/0.30 is telling you something: the
  crowd thinks NO is 70% likely. We follow that conviction rather than
  fighting it.

  - yes_price < 0.45  → BUY NO   (NO is the favored outcome)
  - yes_price > 0.55  → BUY YES  (YES is the favored outcome)
  - 0.45–0.55         → skip     (too close to call)

  Edge = distance of the favored outcome price from 0.5.
  Signals are sorted by edge descending; only the top _TOP_N are returned.

BTC confidence enrichment (applied after initial signal generation):
  For BTC/Bitcoin markets that reference a specific dollar target, we
  compare that target to the live BTC spot price:
    - target is >15% away from spot  → confidence: HIGH
      (the crowd is pricing a large move; direction is likely correct)
    - target is <5% away from spot   → confidence: LOW
      (spot is near the target; outcome is uncertain)
    - otherwise                      → confidence: MEDIUM

Filters applied (in order):
  1. Time filter  — resolves in 3–30 days
  2. Liquidity    — >= $5,000  (configurable via SIGNAL_MIN_LIQUIDITY)
  3. Price bounds — yes_price in (0.05, 0.95); ignore near-resolved markets
  4. Direction    — yes_price outside [0.45, 0.55] (dead zone skipped)

Entry point: SignalEngine.evaluate_all(markets) -> list[Signal]
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from loguru import logger


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

class SignalType(str, Enum):
    YES = "YES"
    NO = "NO"


class Confidence(str, Enum):
    HIGH   = "HIGH"    # target >15% from spot — direction very likely correct
    MEDIUM = "MEDIUM"  # default; no special price context
    LOW    = "LOW"     # target <5% from spot — outcome is a coin-flip near boundary


@dataclass
class Signal:
    market_id: str
    question: str
    signal_type: SignalType    # which outcome to buy
    yes_price: float           # raw yes_price from market data
    no_price: float            # 1 - yes_price
    market_price: float        # price of the signalled outcome
    edge: float                # distance of favored price from 0.5 (always positive)
    recommended_size: float    # USDC
    reason: str                # human-readable explanation
    confidence: Confidence = field(default=Confidence.MEDIUM)
    confidence_reason: str = field(default="")

    def pretty(self) -> str:
        bar = "█" * int(self.market_price * 20)
        conf_tag = f"[{self.confidence.value}]"
        conf_note = f"  Conf   : {conf_tag} {self.confidence_reason}\n" if self.confidence_reason else f"  Conf   : {conf_tag}\n"
        return (
            f"\n{'─' * 68}\n"
            f"  BUY {self.signal_type.value:<3}  |  ${self.recommended_size:.0f} USDC  "
            f"|  YES {self.yes_price:.3f}  /  NO {self.no_price:.3f}\n"
            f"  Market : {self.question[:64]}\n"
            f"  Price  : {self.market_price:.3f}  [{bar:<20}]\n"
            f"  Edge   : {self.edge:+.4f}  (distance from 0.500)\n"
            f"{conf_note}"
            f"  Reason : {self.reason}\n"
            f"  ID     : {self.market_id}"
        )


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_MIN_DAYS      = int(os.getenv("SIGNAL_MIN_DAYS", 3))
_MAX_DAYS      = int(os.getenv("SIGNAL_MAX_DAYS", 30))
_MIN_LIQUIDITY = float(os.getenv("SIGNAL_MIN_LIQUIDITY", 5_000))
_PRICE_MIN     = 0.05
_PRICE_MAX     = 0.95
_DEAD_ZONE_LO  = 0.45
_DEAD_ZONE_HI  = 0.55
_TOP_N         = int(os.getenv("SIGNAL_TOP_N", 20))
_FLAT_SIZE     = float(os.getenv("SIGNAL_SIZE", 5.0))

# BTC confidence thresholds
_BTC_HIGH_THRESHOLD = 0.15   # target is >15% away from spot → HIGH
_BTC_LOW_THRESHOLD  = 0.05   # target is  <5% away from spot → LOW

# Sports market exclusion — keywords that identify markets we have no edge on
_SPORTS_KEYWORDS = re.compile(
    r"\bvs\.?\s|\bUFC\b|\bNBA\b|\bNFL\b|\bMLB\b|\bNHL\b"
    r"|\bmatch\b|\bgame\b|\bO/U\b|\bsets?\b",
    re.IGNORECASE,
)

# Regex: capture dollar amounts like $62,000 or $62000 or $62k (case-insensitive)
_DOLLAR_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)\s*k?\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class SignalEngine:
    def __init__(self):
        self.min_liquidity    = _MIN_LIQUIDITY
        self.recommended_size = _FLAT_SIZE
        self._now = lambda: datetime.now(timezone.utc)

    # ------------------------------------------------------------------
    # Filters
    # ------------------------------------------------------------------

    def _check_time(self, end_date: str) -> str | None:
        if not end_date:
            return "missing end_date"
        try:
            end_dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
        except ValueError:
            return f"unparseable end_date: {end_date!r}"
        days_left = (end_dt - self._now()).total_seconds() / 86_400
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

    @staticmethod
    def _check_sports(question: str) -> str | None:
        m = _SPORTS_KEYWORDS.search(question)
        if m:
            return f"sports market excluded (matched {m.group()!r})"
        return None

    # ------------------------------------------------------------------
    # Direction logic
    # ------------------------------------------------------------------

    def _direction(
        self, yes_price: float
    ) -> tuple[SignalType, float, float, str] | None:
        no_price = round(1.0 - yes_price, 6)

        if yes_price < _DEAD_ZONE_LO:
            edge = round(no_price - 0.5, 4)
            reason = (
                f"NO is favored at {no_price:.3f} "
                f"(yes_price={yes_price:.3f} implies crowd expects NO) — buying NO"
            )
            return SignalType.NO, no_price, edge, reason

        if yes_price > _DEAD_ZONE_HI:
            edge = round(yes_price - 0.5, 4)
            reason = (
                f"YES is favored at {yes_price:.3f} "
                f"(crowd conviction for YES) — buying YES"
            )
            return SignalType.YES, yes_price, edge, reason

        return None

    # ------------------------------------------------------------------
    # BTC confidence enrichment
    # ------------------------------------------------------------------

    @staticmethod
    def _is_btc_market(question: str) -> bool:
        return bool(re.search(r"\bBTC\b|Bitcoin", question, re.IGNORECASE))

    @staticmethod
    def _parse_target_price(question: str) -> Optional[float]:
        """
        Extract the first dollar amount from a market question.
        Handles: $62,000  $62000  $62k  $1.5k  $84,000
        Returns None if no dollar amount is found.
        """
        match = _DOLLAR_RE.search(question)
        if not match:
            return None
        raw = match.group(1).replace(",", "")
        value = float(raw)
        # Handle shorthand like "$84k"
        if question[match.end()-1:match.end()].lower() == "k" or \
           question[match.start():match.end()].lower().endswith("k"):
            if value < 10_000:   # $84k not $84,000k
                value *= 1_000
        return value

    @staticmethod
    def _btc_confidence(
        target: float, spot: float
    ) -> tuple[Confidence, str]:
        """Return (Confidence, reason_string) based on distance from spot."""
        if spot <= 0:
            return Confidence.MEDIUM, "could not determine spot price"
        pct_away = abs(target - spot) / spot
        direction = "above" if target > spot else "below"
        if pct_away > _BTC_HIGH_THRESHOLD:
            return (
                Confidence.HIGH,
                f"target ${target:,.0f} is {pct_away:.1%} {direction} spot "
                f"${spot:,.0f} — large move required, direction likely correct",
            )
        if pct_away < _BTC_LOW_THRESHOLD:
            return (
                Confidence.LOW,
                f"target ${target:,.0f} is only {pct_away:.1%} {direction} spot "
                f"${spot:,.0f} — too close to call",
            )
        return (
            Confidence.MEDIUM,
            f"target ${target:,.0f} is {pct_away:.1%} {direction} spot ${spot:,.0f}",
        )

    def _enrich_btc_confidence(
        self, signals: list[Signal], btc_spot: Optional[float]
    ) -> None:
        """Mutate BTC-related signals in-place with confidence scores."""
        if btc_spot is None:
            return
        for s in signals:
            if not self._is_btc_market(s.question):
                continue
            target = self._parse_target_price(s.question)
            if target is None:
                s.confidence_reason = f"BTC market — no price target parsed; spot ${btc_spot:,.0f}"
                continue
            s.confidence, s.confidence_reason = self._btc_confidence(target, btc_spot)

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def evaluate(self, market: dict) -> Signal | None:
        yes_price = market.get("yes_price")
        liquidity = float(market.get("liquidity") or 0)
        end_date  = market.get("end_date", "")

        for rejection in (
            self._check_time(end_date),
            self._check_liquidity(liquidity),
            self._check_price_bounds(yes_price),
            self._check_sports(market.get("question", "")),
        ):
            if rejection:
                logger.debug(f"[{market.get('market_id')}] skip — {rejection}")
                return None

        result = self._direction(yes_price)
        if result is None:
            logger.debug(
                f"[{market.get('market_id')}] skip — "
                f"yes_price {yes_price:.3f} in dead zone [{_DEAD_ZONE_LO}, {_DEAD_ZONE_HI}]"
            )
            return None

        signal_type, market_price, edge, reason = result
        return Signal(
            market_id=str(market["market_id"]),
            question=market.get("question", ""),
            signal_type=signal_type,
            yes_price=yes_price,
            no_price=round(1.0 - yes_price, 6),
            market_price=market_price,
            edge=edge,
            recommended_size=self.recommended_size,
            reason=reason,
        )

    async def evaluate_all(
        self, markets: list[dict], fetch_btc: bool = True
    ) -> list[Signal]:
        """
        Evaluate all markets, enrich BTC signals with live confidence scores,
        sort by edge descending, return top _TOP_N signals.

        fetch_btc=False skips the CoinGecko call (useful in tests / offline runs).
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
        top = signals[:_TOP_N]

        # Enrich BTC signals with live spot price
        btc_spot: Optional[float] = None
        if fetch_btc and any(self._is_btc_market(s.question) for s in top):
            try:
                from .pricer import get_btc_price
                btc_spot = await get_btc_price()
                logger.info(f"[SignalEngine] BTC spot: ${btc_spot:,.2f}")
            except Exception as exc:
                logger.warning(f"[SignalEngine] BTC price fetch failed: {exc}")

        self._enrich_btc_confidence(top, btc_spot)

        logger.info(
            f"SignalEngine: {len(markets)} markets evaluated → "
            f"{len(signals)} signals → returning top {len(top)}"
        )
        return top

    @staticmethod
    def print_signals(signals: list[Signal]) -> None:
        if not signals:
            logger.info("No signals this cycle.")
            return
        print(f"\n{'═' * 68}")
        print(f"  {len(signals)} SIGNAL(S) — sorted by edge (top {_TOP_N} shown)")
        print(f"{'═' * 68}")
        for s in signals:
            print(s.pretty())
        print(f"\n{'═' * 68}\n")
