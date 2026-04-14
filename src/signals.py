"""
signals.py

Evaluates candidate markets (from scanner.py) and generates trade signals.

Strategy — follow the favored side in high-liquidity markets:
  - yes_price < 0.45  → BUY NO   (crowd expects NO)
  - yes_price > 0.55  → BUY YES  (crowd expects YES)
  - 0.45–0.55         → skip     (too close to call)
  Edge = distance of favored price from 0.5; top _TOP_N returned.

Price validation (applied after signal generation):
  For crypto/gold markets that reference a specific price target, we
  fetch live spot prices and check whether the current price confirms
  or contradicts the signal direction.

  Confidence levels:
    CONFLICT — signal direction contradicts where price currently sits
               (e.g. market says NO to "XRP above $1.60" but XRP=$2.31)
               These are the most interesting: potential mispricing.
    HIGH     — signal confirmed by large margin (spot >15% from target)
    MEDIUM   — signal confirmed but margin is moderate (5–15%)
    LOW      — target is very close to spot (<5%) — uncertain outcome

  price_vs_target field:
    (current_spot - target) / target  — positive = spot is above target

Filters applied (in order):
  1. Time filter  — resolves in 3–30 days
  2. Liquidity    — >= $5,000
  3. Price bounds — yes_price in (0.05, 0.95)
  4. Sports       — excludes sports markets
  5. Direction    — yes_price outside dead zone [0.45, 0.55]

Output sort: CONFLICT → HIGH → MEDIUM → LOW, then by edge within tier.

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
    NO  = "NO"


class Confidence(str, Enum):
    CONFLICT   = "CONFLICT"    # signal direction contradicts live price — investigate
    NEWS_BOOST = "NEWS_BOOST"  # price-confirmed + matching news < NEWS_BOOST_MAX_AGE_MINUTES old
    HIGH       = "HIGH"        # confirmed, spot far from target (>15%)
    MEDIUM     = "MEDIUM"      # confirmed, moderate distance (5–15%)
    LOW        = "LOW"         # confirmed, but very close to target (<5%)

    @property
    def sort_key(self) -> int:
        return {"CONFLICT": 0, "NEWS_BOOST": 1, "HIGH": 2, "MEDIUM": 3, "LOW": 4}[self.value]


@dataclass
class Signal:
    market_id:        str
    question:         str
    signal_type:      SignalType
    yes_price:        float
    no_price:         float
    market_price:     float          # price of the signalled outcome
    edge:             float          # distance of favored price from 0.5
    recommended_size: float          # USDC
    reason:           str
    confidence:       Confidence     = field(default=Confidence.MEDIUM)
    confidence_reason: str           = field(default="")
    price_vs_target:  Optional[float] = field(default=None)  # (spot-target)/target
    end_date:         str            = field(default="")      # ISO datetime from Gamma API
    category:         str            = field(default="OTHER") # CRYPTO|POLITICS|MACRO|SPORTS|TECH|OTHER
    news_headline:    str            = field(default="")      # top matching news headline (if any)
    news_age_minutes: int            = field(default=-1)      # minutes since news published (-1 = none)
    end_date_days:    float          = field(default=-1.0)    # days until resolution (-1 = unknown)

    def pretty(self) -> str:
        bar = "█" * int(self.market_price * 20)
        pvt = (
            f"  Spot   : {self.price_vs_target:+.1%} vs target\n"
            if self.price_vs_target is not None else ""
        )
        conf_note = (
            f"  Conf   : [{self.confidence.value}] {self.confidence_reason}\n"
            if self.confidence_reason else
            f"  Conf   : [{self.confidence.value}]\n"
        )
        return (
            f"\n{'─' * 72}\n"
            f"  BUY {self.signal_type.value:<3}  |  ${self.recommended_size:.0f} USDC  "
            f"|  YES {self.yes_price:.3f}  /  NO {self.no_price:.3f}\n"
            f"  Market : {self.question[:68]}\n"
            f"  Price  : {self.market_price:.3f}  [{bar:<20}]\n"
            f"  Edge   : {self.edge:+.4f}  (distance from 0.500)\n"
            f"{pvt}"
            f"{conf_note}"
            f"  Reason : {self.reason}\n"
            f"  ID     : {self.market_id}"
        )


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_PRICE_MIN    = 0.05
_PRICE_MAX    = 0.95
_DEAD_ZONE_LO = 0.45
_DEAD_ZONE_HI = 0.55

_HIGH_THRESHOLD    = 0.15   # spot >15% from target → HIGH
_LOW_THRESHOLD     = 0.05   # spot <5% from target  → LOW
_SHORT_TERM_MAX_DAYS = 7    # markets resolving within this many days are SHORT_TERM

_MAX_ENTRY_YES = float(os.getenv("MAX_ENTRY_YES", "0.90"))

# Minimum EV filter for high-priced NO positions
# A NO at 0.95 only pays 5.3% if correct — not worth it without strong conviction.
# Require HIGH confidence AND spot >25% away from target to pass.
_EV_NO_MIN_PRICE = 0.85   # NO positions at or above this price are subject to the filter
_EV_MIN_PVT      = 0.25   # spot must be >25% from target

# Sports exclusion — matches question prefixes/keywords common to sports markets
_SPORTS_RE = re.compile(
    # Structural prefixes used by Polymarket sports market titles
    r"(?:^|\b\d+H\s)Spread:\s|^Winner:\s|^Map\s\d+:\s|^Game\s\d+:\s"
    r"|^Game\s+Handicap:\s|^Games\s+Total:\s"
    # Head-to-head marker
    r"|\bvs\.?\s"
    # League/organisation abbreviations
    r"|\bUFC\b|\bNBA\b|\bNFL\b|\bMLB\b|\bNHL\b|\bNCAAB\b|\bNCAAF\b"
    # Generic sports vocabulary
    r"|\bmatch\b|\bO/U\b|\bsets?\b|\bmoneyline\b|\bhandicap\b"
    # "Will X win on YYYY-MM-DD?" — daily match result markets
    r"|\bwin on \d{4}-\d{2}-\d{2}\b",
    re.IGNORECASE,
)

# Dollar amount parser: $62,000 / $62000 / $84k / $1.5k
_DOLLAR_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)\s*(k)?\b", re.IGNORECASE)

# Asset detection: question keyword → pricer asset name
_ASSET_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\bBTC\b|Bitcoin",          re.IGNORECASE), "bitcoin"),
    (re.compile(r"\bETH\b|Ethereum",         re.IGNORECASE), "ethereum"),
    (re.compile(r"\bXRP\b",                  re.IGNORECASE), "ripple"),
    (re.compile(r"\bHYPE\b|Hyperliquid",     re.IGNORECASE), "hyperliquid"),
    (re.compile(r"\bSOL\b|Solana",           re.IGNORECASE), "solana"),
    (re.compile(r"\bGold\b(?!\s+(?:Cards?|medal))|\bGC\b|\bXAU\b", re.IGNORECASE), "gold"),
    (re.compile(r"\bSilver\b|\bXAG\b",           re.IGNORECASE), "silver"),
    (re.compile(r"\bCrude Oil\b|\bWTI\b|\bCL\b", re.IGNORECASE), "crude_oil"),
]

# Question-direction keywords (price targets: avoid bare "over"/"drop" to reduce false positives)
_UPWARD_RE   = re.compile(
    r"\babove\b|\bexceed\b|\bhigher\b|\breach\b|\bhit high\b|\(HIGH\)"
    r"|\bover\s+\$|\bover\s+\d",  # "over $X" or "over 100", not "game over"
    re.IGNORECASE,
)
_DOWNWARD_RE = re.compile(
    r"\bbelow\b|\bdip\s+to\b|\bdip\s+below\b|\bhit low\b|\bunder\b|\blow\b|\(LOW\)"
    r"|\bdrop\s+to\b|\bdrop\s+below\b",  # "drop to/below $X", not "drop in attendance"
    re.IGNORECASE,
)

# Public API for correlator
ASSET_PATTERNS = _ASSET_PATTERNS
DOLLAR_RE     = _DOLLAR_RE
UPWARD_RE     = _UPWARD_RE
DOWNWARD_RE   = _DOWNWARD_RE

# Category detection — ordered: CRYPTO first (wins over SPORTS for "BTC vs the Super Bowl")
_CATEGORY_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(
        r'\bBTC\b|bitcoin|\bETH\b|ethereum|\bSOL\b|solana|\bXRP\b|ripple'
        r'|\bHYPE\b|hyperliquid|\bcrypto\b|\btoken\b',
        re.IGNORECASE,
    ), "CRYPTO"),
    (re.compile(
        r'\belection\b|\bpresident\b|\bminister\b|\bvote\b|\bcongress\b'
        r'|\bsenate\b|\btrump\b|\bbiden\b',
        re.IGNORECASE,
    ), "POLITICS"),
    (re.compile(
        r'\bfed\b|\binflation\b|\bgdp\b|\brecession\b|\brate\b|\btariff\b|\bdollar\b',
        re.IGNORECASE,
    ), "MACRO"),
    (re.compile(
        r'\bnba\b|\bnfl\b|\bnhl\b|\bmlb\b|\bsoccer\b|\bfootball\b'
        r'|\btennis\b|\bgolf\b|\bf1\b',
        re.IGNORECASE,
    ), "SPORTS"),
    (re.compile(
        r'\bai\b|\bapple\b|\bgoogle\b|\bmicrosoft\b|\bopenai\b|\banthropics?\b|\bmeta\b',
        re.IGNORECASE,
    ), "TECH"),
]


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class SignalEngine:
    def __init__(self):
        self.min_liquidity    = float(os.getenv("SIGNAL_MIN_LIQUIDITY", 5_000))
        self.recommended_size = float(os.getenv("SIGNAL_SIZE", 1.0))
        self.min_days         = int(os.getenv("SIGNAL_MIN_DAYS", 3))
        self.max_days         = int(os.getenv("SIGNAL_MAX_DAYS", 30))
        self.top_n            = int(os.getenv("SIGNAL_TOP_N", 20))
        self.pool_size        = int(os.getenv("SIGNAL_POOL_SIZE", 100))
        self._now             = lambda: datetime.now(timezone.utc)
        # Sizing: "flat" = same size for all; "confidence" = scale by tier
        self._sizing          = (os.getenv("SIGNAL_SIZING", "flat") or "flat").lower()
        self._size_high       = float(os.getenv("SIGNAL_SIZE_HIGH", "1.0"))
        self._size_medium     = float(os.getenv("SIGNAL_SIZE_MEDIUM", "1.0"))
        self._size_low        = float(os.getenv("SIGNAL_SIZE_LOW", "1.0"))
        # CONFLICT not traded; size 0 for display consistency
        self._size_conflict   = 0.0

    def _size_for_confidence(self, confidence: Confidence) -> float:
        """Return recommended USDC size for this confidence tier (flat or weighted)."""
        if self._sizing != "confidence":
            return self.recommended_size
        if confidence == Confidence.CONFLICT:
            return self._size_conflict
        if confidence == Confidence.NEWS_BOOST:
            return self._size_high  # news-boosted trades get same sizing as HIGH
        if confidence == Confidence.HIGH:
            return self._size_high
        if confidence == Confidence.MEDIUM:
            return self._size_medium
        if confidence == Confidence.LOW:
            return self._size_low
        return self.recommended_size

    # ------------------------------------------------------------------
    # Filters
    # ------------------------------------------------------------------

    def _days_until(self, end_date: str) -> float:
        """Return days from now until end_date, or -1.0 if unparseable."""
        if not end_date:
            return -1.0
        try:
            end_dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
            return (end_dt - self._now()).total_seconds() / 86_400
        except ValueError:
            return -1.0

    def _check_time(self, end_date: str) -> str | None:
        if not end_date:
            return "missing end_date"
        try:
            end_dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
        except ValueError:
            return f"unparseable end_date: {end_date!r}"
        days_left = (end_dt - self._now()).total_seconds() / 86_400
        if days_left < self.min_days:
            return f"resolves too soon ({days_left:.1f}d)"
        if days_left > self.max_days:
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

    def _check_entry_ceiling(self, yes_price: float, signal_type: str) -> str | None:
        """Reject entries where there is too little upside headroom.
        YES entries above _MAX_ENTRY_YES or NO entries where yes_price < (1 - _MAX_ENTRY_YES)
        are blocked — the max gain is too small relative to stop-loss risk."""
        if signal_type == "YES" and yes_price > _MAX_ENTRY_YES:
            return f"yes_price {yes_price:.3f} too rich for YES (max {_MAX_ENTRY_YES})"
        if signal_type == "NO" and yes_price < round(1.0 - _MAX_ENTRY_YES, 6):
            return f"yes_price {yes_price:.3f} too low for NO (min {round(1.0 - _MAX_ENTRY_YES, 6)})"
        return None

    @staticmethod
    def _check_sports(question: str) -> str | None:
        m = _SPORTS_RE.search(question)
        if m:
            return f"sports market excluded (matched {m.group()!r})"
        return None

    # ------------------------------------------------------------------
    # Direction
    # ------------------------------------------------------------------

    def _direction(self, yes_price: float) -> tuple[SignalType, float, float, str] | None:
        no_price = round(1.0 - yes_price, 6)
        if yes_price < _DEAD_ZONE_LO:
            edge = round(no_price - 0.5, 4)
            return (
                SignalType.NO, no_price, edge,
                f"NO is favored at {no_price:.3f} "
                f"(yes_price={yes_price:.3f} → crowd expects NO) — buying NO",
            )
        if yes_price > _DEAD_ZONE_HI:
            edge = round(yes_price - 0.5, 4)
            return (
                SignalType.YES, yes_price, edge,
                f"YES is favored at {yes_price:.3f} (crowd conviction for YES) — buying YES",
            )
        return None

    # ------------------------------------------------------------------
    # Price enrichment helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _detect_asset(question: str) -> Optional[str]:
        """Return the pricer asset name if the question references a known asset."""
        for pattern, asset in _ASSET_PATTERNS:
            if pattern.search(question):
                return asset
        return None

    @staticmethod
    def _detect_category(question: str) -> str:
        """Return a market category string. First match wins; CRYPTO checked before SPORTS."""
        for pattern, cat in _CATEGORY_PATTERNS:
            if pattern.search(question):
                return cat
        return "OTHER"

    @staticmethod
    def _parse_target(question: str) -> Optional[float]:
        """
        Extract the first dollar amount from the question.
        Handles: $62,000  $62000  $84k  $1.5k
        """
        m = _DOLLAR_RE.search(question)
        if not m:
            return None
        raw   = m.group(1).replace(",", "")
        value = float(raw)
        if m.group(2) and m.group(2).lower() == "k" and value < 10_000:
            value *= 1_000
        return value

    @staticmethod
    def _question_direction(question: str) -> Optional[str]:
        """
        Return "above" if YES means price > target,
               "below" if YES means price < target,
               None if indeterminate.
        """
        is_up   = bool(_UPWARD_RE.search(question))
        is_down = bool(_DOWNWARD_RE.search(question))
        if is_up and not is_down:
            return "above"
        if is_down and not is_up:
            return "below"
        return None

    @staticmethod
    def _compute_confidence(
        signal_type: SignalType,
        q_direction: str,          # "above" or "below"
        spot:        float,
        target:      float,
        asset:       str,
    ) -> tuple[Confidence, float, str]:
        """
        Returns (Confidence, price_vs_target, reason).

        Confirmation logic:
          YES + "above" → confirmed if spot > target
          YES + "below" → confirmed if spot < target
          NO  + "above" → confirmed if spot < target  (price hasn't reached it)
          NO  + "below" → confirmed if spot > target  (price hasn't dipped)
        """
        pvt = (spot - target) / target  # signed percentage

        # Is the signal confirmed by where spot sits right now?
        if q_direction == "above":
            spot_side_yes = spot > target   # True = price already above target
        else:  # "below"
            spot_side_yes = spot < target   # True = price already below target

        if signal_type == SignalType.YES:
            confirmed = spot_side_yes
        else:  # NO
            confirmed = not spot_side_yes

        pct_away = abs(pvt)
        spot_str = f"${spot:,.2f}" if spot < 1_000 else f"${spot:,.0f}"
        tgt_str  = f"${target:,.2f}" if target < 1_000 else f"${target:,.0f}"
        pos      = "above" if spot > target else "below"

        if not confirmed:
            reason = (
                f"{asset} spot {spot_str} is {pos} target {tgt_str} "
                f"({pvt:+.1%}) — contradicts {signal_type.value} signal"
            )
            return Confidence.CONFLICT, pvt, reason

        # Confirmed — grade by distance
        if pct_away > _HIGH_THRESHOLD:
            conf = Confidence.HIGH
            note = "large move required, direction confirmed"
        elif pct_away < _LOW_THRESHOLD:
            conf = Confidence.LOW
            note = "very close to target — uncertain"
        else:
            conf = Confidence.MEDIUM
            note = "direction confirmed"

        reason = (
            f"{asset} spot {spot_str} is {pct_away:.1%} {pos} target {tgt_str} — {note}"
        )
        return conf, pvt, reason

    # ------------------------------------------------------------------
    # Enrichment pass
    # ------------------------------------------------------------------

    def _enrich_signals(
        self, signals: list[Signal], spot_prices: dict[str, Optional[float]]
    ) -> None:
        """Mutate signals in-place with confidence and price_vs_target."""
        for s in signals:
            asset = self._detect_asset(s.question)
            if asset is None:
                continue
            spot = spot_prices.get(asset)
            if spot is None:
                s.confidence_reason = f"{asset} spot price unavailable"
                continue

            target = self._parse_target(s.question)
            if target is None:
                s.confidence_reason = (
                    f"{asset} spot {spot:,.2f} — no price target found in question"
                )
                continue

            q_dir = self._question_direction(s.question)
            if q_dir is None:
                s.confidence_reason = (
                    f"{asset} spot {spot:,.2f}, target {target:,.2f} "
                    f"— question direction indeterminate"
                )
                continue

            conf, pvt, reason = self._compute_confidence(
                s.signal_type, q_dir, spot, target, asset
            )
            s.confidence       = conf
            s.price_vs_target  = round(pvt, 4)
            s.confidence_reason = reason

    # ------------------------------------------------------------------
    # Minimum EV filter
    # ------------------------------------------------------------------

    @staticmethod
    def _passes_ev_filter(s: Signal) -> bool:
        """
        High-priced NO positions have tiny upside.
        A NO at 0.95 only returns ~5% if correct — barely worth the risk.
        Filter: NO at >= _EV_NO_MIN_PRICE requires confidence == HIGH
                AND |price_vs_target| > _EV_MIN_PVT (spot clearly far from target).
        YES signals with no spot price are also blocked — no real-world validation means no edge.
        """
        # Block YES signals with no spot price — no real-world validation means no edge
        if s.signal_type == SignalType.YES and s.price_vs_target is None:
            return False

        # Block CRYPTO YES — crypto price volatility gaps through stop-loss faster
        # than the 5-minute position check can fire. No edge on YES side for crypto.
        if s.signal_type == SignalType.YES and s.category == "CRYPTO":
            return False

        if s.signal_type != SignalType.NO:
            return True
        if s.market_price < _EV_NO_MIN_PRICE:
            return True
        # Marginal NO: need HIGH confidence AND strong spot-vs-target separation
        if s.confidence != Confidence.HIGH:
            return False
        if s.price_vs_target is None or abs(s.price_vs_target) < _EV_MIN_PVT:
            return False
        return True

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
                f"yes_price {yes_price:.3f} in dead zone"
            )
            return None

        signal_type, market_price, edge, reason = result

        ceiling = self._check_entry_ceiling(yes_price, signal_type.value)
        if ceiling:
            logger.debug(f"[{market.get('market_id')}] skip — {ceiling}")
            return None

        question = market.get("question", "")
        return Signal(
            market_id=str(market["market_id"]),
            question=question,
            signal_type=signal_type,
            yes_price=yes_price,
            no_price=round(1.0 - yes_price, 6),
            market_price=market_price,
            edge=edge,
            recommended_size=self.recommended_size,
            reason=reason,
            end_date=end_date,
            end_date_days=round(self._days_until(end_date), 2),
            category=self._detect_category(question),
        )

    async def evaluate_all(
        self,
        markets: list[dict],
        fetch_prices: bool = True,
        news_items: list | None = None,
    ) -> list[Signal]:
        """
        Evaluate all markets, enrich with live spot prices, optionally apply
        news boost, sort by confidence tier then edge. Returns top _TOP_N signals.

        news_items: list[NewsItem] from NewsFetcher.get_recent_news().
          When provided, any signal whose question matches a news item published
          within NEWS_BOOST_MAX_AGE_MINUTES (default 15) is upgraded to NEWS_BOOST.
        """
        signals: list[Signal] = []
        for market in markets:
            try:
                s = self.evaluate(market)
                if s:
                    signals.append(s)
            except Exception as exc:
                logger.warning(f"Signal error for {market.get('market_id')}: {exc}")

        # Take a wider pool by edge before enrichment so YES signals survive
        # the EV filter (high-edge NO positions dominate a narrow top-N cut)
        signals.sort(key=lambda s: s.edge, reverse=True)
        top = signals[:self.pool_size]

        if fetch_prices:
            # Discover which assets are needed for this top slice
            needed: set[str] = set()
            for s in top:
                asset = self._detect_asset(s.question)
                if asset:
                    needed.add(asset)

            if needed:
                from .pricer import fetch_spot_prices
                try:
                    spot_prices = await fetch_spot_prices(needed)
                    for asset, price in spot_prices.items():
                        if price is not None:
                            logger.info(f"[pricer] {asset:12s} = ${price:,.4f}")
                except Exception as exc:
                    logger.warning(f"[SignalEngine] price fetch failed: {exc}")
                    spot_prices = {}
                self._enrich_signals(top, spot_prices)

        # Set recommended_size by confidence tier when SIGNAL_SIZING=confidence
        for s in top:
            s.recommended_size = self._size_for_confidence(s.confidence)

        # Apply minimum EV filter (after enrichment so confidence is set)
        pre_ev = len(top)
        top = [s for s in top if self._passes_ev_filter(s)]
        ev_dropped = pre_ev - len(top)

        # News boost: elevate HIGH/MEDIUM/LOW → NEWS_BOOST when a matching
        # news item is < NEWS_BOOST_MAX_AGE_MINUTES old.
        _boost_max_age = int(os.getenv("NEWS_BOOST_MAX_AGE_MINUTES", "15"))
        if news_items:
            from .news_fetcher import match_news_to_signal
            for s in top:
                if s.confidence in (Confidence.HIGH, Confidence.MEDIUM, Confidence.LOW) and s.price_vs_target is not None:
                    matches = match_news_to_signal(s, news_items)
                    if matches and matches[0].age_minutes() <= _boost_max_age:
                        best = matches[0]
                        s.confidence      = Confidence.NEWS_BOOST
                        s.news_headline   = best.headline
                        s.news_age_minutes = best.age_minutes()

        # Re-sort: CONFLICT first, then NEWS_BOOST, HIGH, MEDIUM, LOW;
        # within each tier, SHORT_TERM signals (resolving ≤7 days) appear first,
        # then by edge descending.
        def _sort_key(s: Signal) -> tuple:
            is_short = 0 if (0 < s.end_date_days <= _SHORT_TERM_MAX_DAYS) else 1
            return (s.confidence.sort_key, is_short, -s.edge)

        top.sort(key=_sort_key)
        top = top[:self.top_n]

        conflict_n    = sum(1 for s in top if s.confidence == Confidence.CONFLICT)
        news_boost_n  = sum(1 for s in top if s.confidence == Confidence.NEWS_BOOST)
        high_n        = sum(1 for s in top if s.confidence == Confidence.HIGH)
        short_term_n  = sum(1 for s in top if 0 < s.end_date_days <= _SHORT_TERM_MAX_DAYS)
        logger.info(
            f"SignalEngine: {len(markets)} markets → {len(signals)} signals "
            f"→ pool {self.pool_size} → EV dropped {ev_dropped} → returning {len(top)}"
            f" | CONFLICT={conflict_n} NEWS_BOOST={news_boost_n} HIGH={high_n}"
            f" SHORT_TERM={short_term_n}"
        )
        return top

    @staticmethod
    def print_signals(signals: list[Signal]) -> None:
        if not signals:
            logger.info("No signals this cycle.")
            return
        print(f"\n{'═' * 72}")
        print(f"  {len(signals)} SIGNAL(S) — CONFLICT first, then HIGH → MEDIUM → LOW")
        print(f"{'═' * 72}")
        for s in signals:
            print(s.pretty())
        print(f"\n{'═' * 72}\n")
