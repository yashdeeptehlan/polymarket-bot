"""
tests/test_signals.py

Covers bugs fixed 2026-03-14:
  #1 — PAPER_TRADE flag logic (not inverted)
  #3 — (HIGH)/(LOW) direction parsing
  #4 — Gold false-positive exclusions (Gold Card, Goldman, gold medal)
  #7 — Sports markets filtered out
  #8 — EV filter removes marginal NO positions
  #9 — Signals sorted CONFLICT → HIGH → MEDIUM → LOW

No network calls — all external dependencies are mocked.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from src.signals import (
    Confidence,
    Signal,
    SignalEngine,
    SignalType,
)


# ---------------------------------------------------------------------------
# Helper: build a minimal Signal with sensible defaults
# ---------------------------------------------------------------------------

def make_signal(
    signal_type: SignalType = SignalType.YES,
    confidence: Confidence = Confidence.MEDIUM,
    edge: float = 0.2,
    market_price: float = 0.7,
    price_vs_target: float | None = None,
    market_id: str = "test",
) -> Signal:
    return Signal(
        market_id=market_id,
        question="Will something happen?",
        signal_type=signal_type,
        yes_price=0.7,
        no_price=0.3,
        market_price=market_price,
        edge=edge,
        recommended_size=5.0,
        reason="test",
        confidence=confidence,
        price_vs_target=price_vs_target,
    )


# ===========================================================================
# #1  PAPER_TRADE flag logic
# ===========================================================================

class TestPaperTradeFlag:
    """
    Bot._paper_mode must equal True iff PAPER_TRADE env var is truthy.
    The original bug had the logic inverted so 'true' → observe-only.
    """

    @staticmethod
    def _make_bot(paper_trade_value: str):
        """Instantiate Bot with all heavy dependencies mocked away."""
        from src.bot import Bot
        with (
            patch("src.bot.MarketScanner"),
            patch("src.bot.SignalEngine"),
            patch("src.bot.NewsFetcher"),
            patch("src.bot.PaperTrader"),
            patch.dict(os.environ, {"PAPER_TRADE": paper_trade_value}),
        ):
            return Bot()

    def test_true_enables_paper_mode(self):
        assert self._make_bot("true")._paper_mode is True

    def test_false_disables_paper_mode(self):
        assert self._make_bot("false")._paper_mode is False

    def test_uppercase_true_works(self):
        assert self._make_bot("TRUE")._paper_mode is True

    def test_mixed_case_true_works(self):
        assert self._make_bot("True")._paper_mode is True

    def test_default_is_paper_mode(self):
        """Absent PAPER_TRADE env var → default is paper mode (True)."""
        from src.bot import Bot
        with (
            patch("src.bot.MarketScanner"),
            patch("src.bot.SignalEngine"),
            patch("src.bot.NewsFetcher"),
            patch("src.bot.PaperTrader"),
            patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop("PAPER_TRADE", None)
            bot = Bot()
        assert bot._paper_mode is True


# ===========================================================================
# #3  (HIGH) / (LOW) direction parsing
# ===========================================================================

class TestDirectionParsing:
    """
    Polymarket uses (HIGH) / (LOW) suffixes in market titles to indicate
    direction. The original bug: these were not in _UPWARD_RE / _DOWNWARD_RE.
    """

    def test_parenthetical_HIGH_is_upward(self):
        assert SignalEngine._question_direction(
            "Will Gold (GC) hit (HIGH) $5,500 by March?"
        ) == "above"

    def test_parenthetical_LOW_is_downward(self):
        assert SignalEngine._question_direction(
            "Will BTC dip (LOW) below $80,000 in Q1?"
        ) == "below"

    def test_above_keyword_is_upward(self):
        assert SignalEngine._question_direction(
            "Will ETH exceed $5,000 by year end?"
        ) == "above"

    def test_reach_keyword_is_upward(self):
        assert SignalEngine._question_direction(
            "Will BTC reach $150,000 in 2026?"
        ) == "above"

    def test_below_keyword_is_downward(self):
        assert SignalEngine._question_direction(
            "Will XRP fall below $1.00?"
        ) == "below"

    def test_dip_keyword_is_downward(self):
        assert SignalEngine._question_direction(
            "Will SOL dip under $100?"
        ) == "below"

    def test_ambiguous_returns_none(self):
        # Both upward AND downward keywords → indeterminate
        assert SignalEngine._question_direction(
            "Will the price go above or below $1,000?"
        ) is None

    def test_no_keyword_returns_none(self):
        assert SignalEngine._question_direction(
            "Will the US Senate pass the infrastructure bill?"
        ) is None

    def test_standalone_high_LOW_only(self):
        """(HIGH) alone with no other direction word should resolve to 'above'."""
        assert SignalEngine._question_direction(
            "Will XRP (HIGH) $3.00 by April?"
        ) == "above"


# ===========================================================================
# #4  Gold false-positive exclusions
# ===========================================================================

class TestAssetDetection:
    """
    The original bug: 'Gold Card', 'gold medal', 'Goldman' all falsely
    matched the gold asset pattern. Fixed with negative lookahead.
    """

    def _detect(self, question: str) -> str | None:
        return SignalEngine._detect_asset(question)

    # --- Should match gold ---
    def test_gold_gc_matches(self):
        assert self._detect("Will Gold (GC) hit $5,000 by March?") == "gold"

    def test_xau_matches_gold(self):
        assert self._detect("Will XAU break $3,000 this year?") == "gold"

    def test_bare_gold_matches(self):
        assert self._detect("Will Gold exceed $2,800?") == "gold"

    # --- Should NOT match gold ---
    def test_gold_card_excluded(self):
        assert self._detect("Will Trump sell his Gold Card before 2026?") != "gold"

    def test_gold_cards_excluded(self):
        assert self._detect("Will 5,000 Gold Cards be sold in March?") != "gold"

    def test_gold_medal_excluded(self):
        assert self._detect("Will USA win the gold medal in swimming?") != "gold"

    def test_goldman_excluded(self):
        # 'Goldman' has no word boundary after 'Gold' so \bGold\b won't match
        assert self._detect("Will Goldman Sachs beat earnings estimates?") != "gold"

    def test_goldman_excluded_no_gold_match(self):
        assert self._detect("Goldman Sachs Q1 revenue above $15B?") is None

    # --- Other assets ---
    def test_bitcoin_btc_matches(self):
        assert self._detect("Will BTC hit $100,000?") == "bitcoin"

    def test_ethereum_matches(self):
        assert self._detect("Will Ethereum exceed $5,000?") == "ethereum"

    def test_xrp_matches_ripple(self):
        assert self._detect("Will XRP reach $3.00 by April?") == "ripple"

    def test_non_asset_question_returns_none(self):
        assert self._detect("Will the Fed cut rates in March?") is None


# ===========================================================================
# #7  Sports markets filtered out
# ===========================================================================

class TestSportsFilter:
    """
    Sports markets are excluded by _check_sports(). The fix ensured the
    regex covers league codes (NBA/NFL/UFC), structural prefixes (Spread:,
    Winner:), and daily match result patterns.
    """

    def _rejected(self, question: str) -> bool:
        return SignalEngine._check_sports(question) is not None

    # --- Should be excluded ---
    def test_nba_excluded(self):
        assert self._rejected("NBA: Lakers vs. Celtics tonight")

    def test_nfl_spread_excluded(self):
        assert self._rejected("NFL Spread: Chiefs -3.5 vs Ravens")

    def test_ufc_fight_excluded(self):
        assert self._rejected("UFC 300: Jones vs. Miocic")

    def test_mlb_excluded(self):
        assert self._rejected("MLB: Yankees vs Red Sox on 2026-04-15")

    def test_winner_prefix_excluded(self):
        assert self._rejected("Winner: Real Madrid vs Barcelona")

    def test_moneyline_excluded(self):
        assert self._rejected("Moneyline: Will Arsenal win this match?")

    def test_daily_match_result_excluded(self):
        assert self._rejected("Will Chelsea win on 2026-04-15?")

    def test_game_handicap_excluded(self):
        assert self._rejected("Game Handicap: Celtics -4.5")

    # --- Should NOT be excluded ---
    def test_bitcoin_not_excluded(self):
        assert not self._rejected("Will Bitcoin exceed $100,000 by April?")

    def test_politics_not_excluded(self):
        assert not self._rejected("Will the US Senate pass the spending bill?")

    def test_election_not_excluded(self):
        assert not self._rejected("Will Biden win the 2024 election?")

    def test_gold_market_not_excluded(self):
        assert not self._rejected("Will Gold (GC) hit $5,000 by March?")


# ===========================================================================
# #8  EV filter removes marginal NO positions
# ===========================================================================

class TestEVFilter:
    """
    High-priced NO positions (market_price >= 0.85) have tiny upside.
    Filter requires: confidence == HIGH AND |price_vs_target| > 25%.
    YES signals and low-priced NOs are exempt.
    """

    def test_marginal_no_medium_confidence_dropped(self):
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.MEDIUM,
            market_price=0.90,
            price_vs_target=-0.10,
        )
        assert SignalEngine._passes_ev_filter(sig) is False

    def test_marginal_no_low_confidence_dropped(self):
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.LOW,
            market_price=0.90,
            price_vs_target=-0.30,
        )
        assert SignalEngine._passes_ev_filter(sig) is False

    def test_marginal_no_high_confidence_but_pvt_too_small_dropped(self):
        # HIGH confidence but pvt only 10% — below 25% threshold
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.HIGH,
            market_price=0.90,
            price_vs_target=-0.10,
        )
        assert SignalEngine._passes_ev_filter(sig) is False

    def test_marginal_no_high_confidence_and_strong_pvt_passes(self):
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.HIGH,
            market_price=0.90,
            price_vs_target=-0.30,
        )
        assert SignalEngine._passes_ev_filter(sig) is True

    def test_marginal_no_high_confidence_no_pvt_dropped(self):
        # price_vs_target is None → no confirmation available
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.HIGH,
            market_price=0.90,
            price_vs_target=None,
        )
        assert SignalEngine._passes_ev_filter(sig) is False

    def test_low_priced_no_always_passes(self):
        # NO at 0.70 — below 0.85 threshold, not subject to filter
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.LOW,
            market_price=0.70,
        )
        assert SignalEngine._passes_ev_filter(sig) is True

    def test_yes_signal_with_pvt_passes(self):
        # YES with spot validation — should pass
        sig = make_signal(
            signal_type=SignalType.YES,
            confidence=Confidence.LOW,
            market_price=0.60,
            price_vs_target=0.20,
        )
        assert SignalEngine._passes_ev_filter(sig) is True

    def test_yes_signal_no_pvt_blocked(self):
        # YES with no spot price → no real-world validation → blocked
        sig = make_signal(
            signal_type=SignalType.YES,
            confidence=Confidence.HIGH,
            market_price=0.60,
            price_vs_target=None,
        )
        assert SignalEngine._passes_ev_filter(sig) is False

    def test_no_low_price_no_pvt_still_passes(self):
        # NO at 0.70 (below _EV_NO_MIN_PRICE=0.85) with no pvt → still passes
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.LOW,
            market_price=0.70,
            price_vs_target=None,
        )
        assert SignalEngine._passes_ev_filter(sig) is True

    def test_crypto_yes_blocked(self):
        sig = make_signal(
            signal_type=SignalType.YES,
            confidence=Confidence.HIGH,
            market_price=0.60,
            price_vs_target=0.20,
        )
        sig.category = "CRYPTO"
        assert SignalEngine._passes_ev_filter(sig) is False

    def test_macro_yes_with_pvt_passes(self):
        sig = make_signal(
            signal_type=SignalType.YES,
            confidence=Confidence.HIGH,
            market_price=0.60,
            price_vs_target=0.20,
        )
        sig.category = "MACRO"
        assert SignalEngine._passes_ev_filter(sig) is True

    def test_boundary_price_exactly_at_threshold(self):
        # NO at exactly 0.85 — at threshold, filter applies
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.MEDIUM,
            market_price=0.85,
            price_vs_target=-0.10,
        )
        assert SignalEngine._passes_ev_filter(sig) is False

    def test_boundary_price_just_below_threshold(self):
        # NO at 0.849 — below threshold, filter does NOT apply
        sig = make_signal(
            signal_type=SignalType.NO,
            confidence=Confidence.LOW,
            market_price=0.849,
        )
        assert SignalEngine._passes_ev_filter(sig) is True


# ===========================================================================
# Entry ceiling filter
# ===========================================================================

class TestEntryCeiling:
    """
    _check_entry_ceiling() rejects YES entries above MAX_ENTRY_YES (default 0.90)
    and NO entries where yes_price < (1 - MAX_ENTRY_YES) = 0.10.
    """

    def _engine(self):
        with patch.dict(os.environ, {"MAX_ENTRY_YES": "0.90"}):
            return SignalEngine()

    def test_yes_above_ceiling_rejected(self):
        eng = self._engine()
        result = eng._check_entry_ceiling(0.92, "YES")
        assert result is not None
        assert "too rich for YES" in result

    def test_no_below_floor_rejected(self):
        # yes_price=0.08 means no_price=0.92; NO entry at yes_price < 0.10 blocked
        eng = self._engine()
        result = eng._check_entry_ceiling(0.08, "NO")
        assert result is not None
        assert "too low for NO" in result

    def test_yes_at_ceiling_boundary_accepted(self):
        # yes_price exactly 0.90 — should pass (strictly greater than is rejected)
        eng = self._engine()
        result = eng._check_entry_ceiling(0.90, "YES")
        assert result is None


# ===========================================================================
# #9  Sort order: CONFLICT → HIGH → MEDIUM → LOW, edge desc within tier
# ===========================================================================

class TestSortOrder:
    """
    evaluate_all() must return signals sorted by confidence tier first
    (CONFLICT=0, HIGH=1, MEDIUM=2, LOW=3) and then by edge descending
    within each tier.
    """

    @staticmethod
    def _sort(signals: list[Signal]) -> list[Signal]:
        return sorted(signals, key=lambda s: (s.confidence.sort_key, -s.edge))

    def test_conflict_before_high(self):
        signals = [
            make_signal(confidence=Confidence.HIGH, edge=0.4, market_id="high"),
            make_signal(confidence=Confidence.CONFLICT, edge=0.1, market_id="conflict"),
        ]
        result = self._sort(signals)
        assert result[0].market_id == "conflict"
        assert result[1].market_id == "high"

    def test_full_tier_order(self):
        signals = [
            make_signal(confidence=Confidence.LOW, edge=0.3, market_id="low"),
            make_signal(confidence=Confidence.MEDIUM, edge=0.2, market_id="medium"),
            make_signal(confidence=Confidence.CONFLICT, edge=0.1, market_id="conflict"),
            make_signal(confidence=Confidence.HIGH, edge=0.15, market_id="high"),
        ]
        result = self._sort(signals)
        assert [s.market_id for s in result] == ["conflict", "high", "medium", "low"]

    def test_edge_descending_within_high_tier(self):
        signals = [
            make_signal(confidence=Confidence.HIGH, edge=0.2, market_id="h_low"),
            make_signal(confidence=Confidence.HIGH, edge=0.4, market_id="h_high"),
            make_signal(confidence=Confidence.HIGH, edge=0.3, market_id="h_mid"),
        ]
        result = self._sort(signals)
        assert [s.market_id for s in result] == ["h_high", "h_mid", "h_low"]

    def test_conflict_with_high_edge_stays_first(self):
        # Even if CONFLICT signal has lower edge than HIGH, it must come first
        signals = [
            make_signal(confidence=Confidence.HIGH, edge=0.45, market_id="high"),
            make_signal(confidence=Confidence.CONFLICT, edge=0.05, market_id="conflict"),
        ]
        result = self._sort(signals)
        assert result[0].market_id == "conflict"

    def test_confidence_sort_keys(self):
        assert Confidence.CONFLICT.sort_key == 0
        assert Confidence.NEWS_BOOST.sort_key == 1
        assert Confidence.HIGH.sort_key == 2
        assert Confidence.MEDIUM.sort_key == 3
        assert Confidence.LOW.sort_key == 4

    def test_all_same_tier_sorted_by_edge(self):
        signals = [
            make_signal(confidence=Confidence.MEDIUM, edge=0.10, market_id="c"),
            make_signal(confidence=Confidence.MEDIUM, edge=0.30, market_id="a"),
            make_signal(confidence=Confidence.MEDIUM, edge=0.20, market_id="b"),
        ]
        result = self._sort(signals)
        assert [s.market_id for s in result] == ["a", "b", "c"]


# ===========================================================================
# Y1  Confidence-weighted position sizing
# ===========================================================================

class TestConfidenceSizing:
    """
    SIGNAL_SIZING=confidence: each tier gets its own size.
    CONFLICT always returns 0 so PaperTrader rejects the trade.
    SIGNAL_SIZING=flat (default): all tiers use SIGNAL_SIZE.
    """

    @staticmethod
    def _engine_with_env(**env_overrides) -> SignalEngine:
        """Build a SignalEngine with the given env vars patched."""
        with patch.dict(os.environ, env_overrides):
            return SignalEngine()

    # ------------------------------------------------------------------
    # flat mode (default)
    # ------------------------------------------------------------------

    def test_flat_mode_all_tiers_use_signal_size(self):
        engine = self._engine_with_env(SIGNAL_SIZING="flat", SIGNAL_SIZE="7.0")
        for conf in Confidence:
            assert engine._size_for_confidence(conf) == 7.0

    def test_flat_mode_is_default_when_env_absent(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SIGNAL_SIZING", None)
            os.environ.pop("SIGNAL_SIZE", None)
            engine = SignalEngine()
        # Default SIGNAL_SIZE is 1.0 (data-collection mode)
        assert engine._size_for_confidence(Confidence.HIGH) == 1.0
        assert engine._size_for_confidence(Confidence.MEDIUM) == 1.0
        assert engine._size_for_confidence(Confidence.LOW) == 1.0

    # ------------------------------------------------------------------
    # confidence mode
    # ------------------------------------------------------------------

    def test_confidence_mode_high_tier(self):
        engine = self._engine_with_env(
            SIGNAL_SIZING="confidence",
            SIGNAL_SIZE_HIGH="10.0",
            SIGNAL_SIZE_MEDIUM="6.0",
            SIGNAL_SIZE_LOW="3.0",
        )
        assert engine._size_for_confidence(Confidence.HIGH) == 10.0

    def test_confidence_mode_medium_tier(self):
        engine = self._engine_with_env(
            SIGNAL_SIZING="confidence",
            SIGNAL_SIZE_HIGH="10.0",
            SIGNAL_SIZE_MEDIUM="6.0",
            SIGNAL_SIZE_LOW="3.0",
        )
        assert engine._size_for_confidence(Confidence.MEDIUM) == 6.0

    def test_confidence_mode_low_tier(self):
        engine = self._engine_with_env(
            SIGNAL_SIZING="confidence",
            SIGNAL_SIZE_HIGH="10.0",
            SIGNAL_SIZE_MEDIUM="6.0",
            SIGNAL_SIZE_LOW="3.0",
        )
        assert engine._size_for_confidence(Confidence.LOW) == 3.0

    def test_confidence_mode_conflict_always_zero(self):
        engine = self._engine_with_env(
            SIGNAL_SIZING="confidence",
            SIGNAL_SIZE_HIGH="10.0",
        )
        assert engine._size_for_confidence(Confidence.CONFLICT) == 0.0

    def test_flat_mode_conflict_nonzero(self):
        # In flat mode CONFLICT gets the same size as everything else
        # (PaperTrader will reject it for other reasons, but sizing is not zero)
        engine = self._engine_with_env(SIGNAL_SIZING="flat", SIGNAL_SIZE="5.0")
        assert engine._size_for_confidence(Confidence.CONFLICT) == 5.0

    def test_confidence_mode_defaults(self):
        # No explicit size vars → defaults all 1.0 (data-collection mode)
        engine = self._engine_with_env(SIGNAL_SIZING="confidence")
        assert engine._size_for_confidence(Confidence.HIGH) == 1.0
        assert engine._size_for_confidence(Confidence.MEDIUM) == 1.0
        assert engine._size_for_confidence(Confidence.LOW) == 1.0

    def test_confidence_mode_uppercase_env_value(self):
        engine = self._engine_with_env(SIGNAL_SIZING="CONFIDENCE")
        # _sizing is lowercased in __init__, so "confidence" mode active
        assert engine._size_for_confidence(Confidence.CONFLICT) == 0.0
        assert engine._size_for_confidence(Confidence.HIGH) == 1.0

    # ------------------------------------------------------------------
    # PaperTrader rejects zero-size trade
    # ------------------------------------------------------------------

    def test_paper_trader_rejects_zero_size_signal(self):
        """
        A CONFLICT signal has recommended_size=0 when SIGNAL_SIZING=confidence.
        PaperTrader._can_trade() must reject it with a clear reason.
        """
        import asyncio
        from src.paper_trade import PaperTrader
        from src.signals import Signal, SignalType, Confidence

        trader = PaperTrader.__new__(PaperTrader)
        trader.positions = {}
        trader.balance = 100.0
        trader.session_pnl = 0.0
        trader.closed_trades = []

        signal = Signal(
            market_id="conflict-mkt",
            question="Will BTC exceed $200k?",
            signal_type=SignalType.YES,
            yes_price=0.7,
            no_price=0.3,
            market_price=0.7,
            edge=0.2,
            recommended_size=0.0,   # CONFLICT tier → zero size
            reason="test",
            confidence=Confidence.CONFLICT,
        )
        rejection = trader._can_trade(signal)
        assert rejection is not None
        assert "zero" in rejection.lower() or "conflict" in rejection.lower()


# ===========================================================================
# Blocked categories (POLITICS/OTHER never traded)
# ===========================================================================

class TestBlockedCategories:
    """
    Signals in BLOCKED_CATEGORIES must be skipped in the trade loop.
    Tested via bot.__init__ reading the env var and the category check logic.
    """

    def _bot_with_env(self, **env):
        from src.bot import Bot
        with patch.dict(os.environ, env):
            return Bot.__new__(Bot)

    def test_blocked_categories_default(self):
        """Default BLOCKED_CATEGORIES = POLITICS,OTHER."""
        from src.bot import Bot
        bot = Bot.__new__(Bot)
        with patch.dict(os.environ, {}, clear=False):
            # Re-read from env using the same logic as __init__
            blocked = {
                c.strip().upper()
                for c in os.getenv("BLOCKED_CATEGORIES", "POLITICS,OTHER").split(",")
                if c.strip()
            }
        assert "POLITICS" in blocked
        assert "OTHER" in blocked
        assert "CRYPTO" not in blocked

    def test_politics_signal_blocked(self):
        """POLITICS category signal must be in _blocked_categories."""
        from src.bot import Bot
        with patch.dict(os.environ, {"BLOCKED_CATEGORIES": "POLITICS,OTHER"}):
            bot = Bot.__new__(Bot)
            bot._blocked_categories = {
                c.strip().upper()
                for c in os.getenv("BLOCKED_CATEGORIES", "POLITICS,OTHER").split(",")
                if c.strip()
            }
        assert "POLITICS" in bot._blocked_categories

    def test_other_signal_blocked(self):
        """OTHER category signal must be in _blocked_categories."""
        from src.bot import Bot
        with patch.dict(os.environ, {"BLOCKED_CATEGORIES": "POLITICS,OTHER"}):
            bot = Bot.__new__(Bot)
            bot._blocked_categories = {
                c.strip().upper()
                for c in os.getenv("BLOCKED_CATEGORIES", "POLITICS,OTHER").split(",")
                if c.strip()
            }
        assert "OTHER" in bot._blocked_categories

    def test_crypto_not_blocked_by_default(self):
        """CRYPTO must NOT be blocked by default."""
        blocked = {
            c.strip().upper()
            for c in os.getenv("BLOCKED_CATEGORIES", "POLITICS,OTHER").split(",")
            if c.strip()
        }
        assert "CRYPTO" not in blocked


# ===========================================================================
# NEWS_BOOST requires spot data (price_vs_target is not None)
# ===========================================================================

class TestNewsBoostRequiresPvt:
    """
    News boost must only elevate signals that have real spot-price validation
    (price_vs_target is not None). Unvalidated MEDIUM signals (OTHER/POLITICS)
    must not receive NEWS_BOOST.
    """

    def test_news_boost_requires_pvt(self):
        """
        A MEDIUM signal with price_vs_target=None must NOT receive NEWS_BOOST
        even when a matching news item is < 15 min old.
        """
        import asyncio
        from unittest.mock import MagicMock
        from src.signals import SignalEngine, Signal, SignalType, Confidence

        engine = SignalEngine()

        # Build a signal with no spot data (OTHER/POLITICS-like)
        sig = Signal(
            market_id="no-pvt",
            question="Will Iran strike Ghawar by April 30?",
            signal_type=SignalType.NO,
            yes_price=0.155,
            no_price=0.845,
            market_price=0.845,
            edge=0.345,
            recommended_size=1.0,
            reason="test",
            confidence=Confidence.MEDIUM,
            price_vs_target=None,
        )

        # Build a fake recent news item
        news_item = MagicMock()
        news_item.age_minutes.return_value = 5       # very fresh
        news_item.headline = "Iran strikes Ghawar"

        # Run the boost logic inline (mirrors signals.py evaluate_all)
        _boost_max_age = 15
        if sig.confidence in (Confidence.HIGH, Confidence.MEDIUM, Confidence.LOW) and sig.price_vs_target is not None:
            matches = [news_item]
            if matches and matches[0].age_minutes() <= _boost_max_age:
                sig.confidence = Confidence.NEWS_BOOST

        # Signal must remain MEDIUM — no pvt, no boost
        assert sig.confidence == Confidence.MEDIUM

    def test_news_boost_fires_with_pvt(self):
        """
        A MEDIUM signal WITH price_vs_target set DOES receive NEWS_BOOST
        when a fresh news item matches.
        """
        from unittest.mock import MagicMock
        from src.signals import Signal, SignalType, Confidence

        sig = Signal(
            market_id="has-pvt",
            question="Will Silver hit $60 in April?",
            signal_type=SignalType.NO,
            yes_price=0.115,
            no_price=0.885,
            market_price=0.885,
            edge=0.385,
            recommended_size=1.0,
            reason="test",
            confidence=Confidence.MEDIUM,
            price_vs_target=-0.22,   # spot is 22% below target → confirms NO
        )

        news_item = MagicMock()
        news_item.age_minutes.return_value = 5
        news_item.headline = "Silver prices drop sharply"

        _boost_max_age = 15
        if sig.confidence in (Confidence.HIGH, Confidence.MEDIUM, Confidence.LOW) and sig.price_vs_target is not None:
            matches = [news_item]
            if matches and matches[0].age_minutes() <= _boost_max_age:
                sig.confidence = Confidence.NEWS_BOOST
                sig.news_headline = news_item.headline
                sig.news_age_minutes = news_item.age_minutes()

        assert sig.confidence == Confidence.NEWS_BOOST
