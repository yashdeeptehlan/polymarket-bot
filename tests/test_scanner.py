"""
tests/test_scanner.py

Covers bugs fixed 2026-03-14:
  #2 — Deduplication removes duplicate market_ids
  #5 — Balance restoration from JSONL is correct
  #6 — Session P&L persists across restarts via session.json

No network calls — PaperTrader is constructed via __new__ with patched paths.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

import src.paper_trade as paper_trade_module
from src.paper_trade import PaperTrader, _STARTING_BALANCE
from src.scanner import MarketScanner


# ---------------------------------------------------------------------------
# JSONL record helpers
# ---------------------------------------------------------------------------

def _open_record(market_id: str, size_usdc: float, entry_price: float) -> str:
    shares = round(size_usdc / entry_price, 6)
    return json.dumps({
        "event": "open",
        "market_id": market_id,
        "question": f"Question for {market_id}",
        "signal_type": "YES",
        "entry_price": entry_price,
        "size_usdc": size_usdc,
        "shares": shares,
        "opened_at": "2026-01-01T00:00:00+00:00",
        "timestamp": "2026-01-01T00:00:01+00:00",
    })


def _close_record(
    market_id: str,
    size_usdc: float,
    entry_price: float,
    exit_price: float,
) -> str:
    shares = round(size_usdc / entry_price, 6)
    pnl = round((exit_price - entry_price) * shares, 4)
    return json.dumps({
        "event": "close",
        "market_id": market_id,
        "question": f"Question for {market_id}",
        "signal_type": "YES",
        "entry_price": entry_price,
        "exit_price": exit_price,
        "size_usdc": size_usdc,
        "shares": shares,
        "pnl": pnl,
        "opened_at": "2026-01-01T00:00:00+00:00",
        "closed_at": "2026-01-02T00:00:00+00:00",
        "timestamp": "2026-01-02T00:00:01+00:00",
    })


def _make_trader(log_path: Path, session_path: Path) -> PaperTrader:
    """
    Construct a PaperTrader bypassing __init__, set explicit paths,
    then replay the trade log and session file.
    PAPER_BALANCE is forced to _STARTING_BALANCE so arithmetic is predictable.
    """
    trader = PaperTrader.__new__(PaperTrader)
    trader.positions = {}
    trader.closed_trades = []
    trader.session_pnl = 0.0
    trader.trade_log_path = log_path
    trader.balance = _STARTING_BALANCE

    with (
        patch.dict(os.environ, {"PAPER_BALANCE": str(_STARTING_BALANCE)}),
        patch.object(paper_trade_module, "_SESSION_FILE", session_path),
    ):
        trader._load_positions()
        trader._load_session_pnl()

    return trader


# ===========================================================================
# #2  Deduplication
# ===========================================================================

class TestDeduplication:
    """
    MarketScanner._dedup() must remove duplicate market_ids, keeping the
    first occurrence. The original bug allowed duplicates to flow through
    into signals, causing double-counting.
    """

    def test_removes_duplicate_ids(self):
        markets = [
            {"market_id": "A", "question": "First occurrence"},
            {"market_id": "B", "question": "Unique"},
            {"market_id": "A", "question": "Duplicate — must be dropped"},
        ]
        result = MarketScanner._dedup(markets, "test")
        assert len(result) == 2
        assert [m["market_id"] for m in result] == ["A", "B"]

    def test_keeps_first_occurrence_not_last(self):
        markets = [
            {"market_id": "X", "question": "Keep this"},
            {"market_id": "X", "question": "Drop this"},
        ]
        result = MarketScanner._dedup(markets, "test")
        assert result[0]["question"] == "Keep this"

    def test_no_duplicates_unchanged(self):
        markets = [
            {"market_id": "X", "question": "Q1"},
            {"market_id": "Y", "question": "Q2"},
            {"market_id": "Z", "question": "Q3"},
        ]
        assert len(MarketScanner._dedup(markets, "test")) == 3

    def test_empty_input_returns_empty(self):
        assert MarketScanner._dedup([], "test") == []

    def test_all_duplicates_collapse_to_one(self):
        markets = [{"market_id": "A", "question": f"Q{i}"} for i in range(5)]
        result = MarketScanner._dedup(markets, "test")
        assert len(result) == 1
        assert result[0]["question"] == "Q0"

    def test_multiple_duplicate_groups(self):
        markets = [
            {"market_id": "A", "question": "A1"},
            {"market_id": "B", "question": "B1"},
            {"market_id": "A", "question": "A2"},
            {"market_id": "C", "question": "C1"},
            {"market_id": "B", "question": "B2"},
        ]
        result = MarketScanner._dedup(markets, "test")
        assert len(result) == 3
        assert [m["market_id"] for m in result] == ["A", "B", "C"]


# ===========================================================================
# #5  Balance restoration from JSONL
# ===========================================================================

class TestBalanceRestoration:
    """
    PaperTrader._load_positions() replays the full JSONL on startup.
    The original bug restored balance by only subtracting open position costs,
    ignoring P&L from prior-session closed trades — producing a wrong balance.
    """

    def test_empty_log_keeps_starting_balance(self, tmp_path):
        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")
        trader = _make_trader(log, tmp_path / "session.json")
        assert trader.balance == pytest.approx(_STARTING_BALANCE)
        assert trader.positions == {}

    def test_open_trades_deducted_from_balance(self, tmp_path):
        log = tmp_path / "paper_trades.jsonl"
        log.write_text(
            _open_record("m1", 5.0, 0.5) + "\n" +
            _open_record("m2", 5.0, 0.4) + "\n"
        )
        trader = _make_trader(log, tmp_path / "session.json")
        # $100 - $5 - $5 = $90
        assert trader.balance == pytest.approx(_STARTING_BALANCE - 10.0)
        assert set(trader.positions.keys()) == {"m1", "m2"}

    def test_closed_trade_restores_stake_plus_pnl(self, tmp_path):
        # Open m1 at 0.5 ($5), close at 1.0 (WIN: +$5 profit), open m2 at 0.4 ($5)
        # $100 - $5 (open m1) + $10 (close m1: stake + profit) - $5 (open m2) = $100
        log = tmp_path / "paper_trades.jsonl"
        log.write_text(
            _open_record("m1", 5.0, 0.5) + "\n" +
            _close_record("m1", 5.0, 0.5, 1.0) + "\n" +
            _open_record("m2", 5.0, 0.4) + "\n"
        )
        trader = _make_trader(log, tmp_path / "session.json")
        assert trader.balance == pytest.approx(100.0)
        assert "m1" not in trader.positions
        assert "m2" in trader.positions

    def test_losing_trade_reduces_balance_by_net_loss(self, tmp_path):
        # Open $5 at 0.5, close at 0.0 (total loss): pnl = -$5
        # balance: $100 - $5 (open) + ($5 + -$5) (close) = $95
        log = tmp_path / "paper_trades.jsonl"
        log.write_text(
            _open_record("m1", 5.0, 0.5) + "\n" +
            _close_record("m1", 5.0, 0.5, 0.0) + "\n"
        )
        trader = _make_trader(log, tmp_path / "session.json")
        assert trader.balance == pytest.approx(_STARTING_BALANCE - 5.0)
        assert trader.positions == {}

    def test_multi_session_restart_balance(self, tmp_path):
        """
        Simulates a second-session startup: JSONL has full prior history.
        Opened 3 trades, closed 2 (one win +$2, one loss -$1), one still open.
        """
        # $100 - $5 - $5 - $5 = $85 (three opens)
        # close m1 win: $85 + $5 + $2 = $92
        # close m2 loss: $92 + $5 - $1 = $96
        # m3 still open at $5
        log = tmp_path / "paper_trades.jsonl"
        log.write_text(
            _open_record("m1", 5.0, 0.5) + "\n" +
            _open_record("m2", 5.0, 0.5) + "\n" +
            _open_record("m3", 5.0, 0.5) + "\n" +
            _close_record("m1", 5.0, 0.5, 0.7) + "\n" +   # pnl = +$2
            _close_record("m2", 5.0, 0.5, 0.4) + "\n"     # pnl = -$1
        )
        trader = _make_trader(log, tmp_path / "session.json")
        assert trader.balance == pytest.approx(96.0)
        assert set(trader.positions.keys()) == {"m3"}

    def test_closed_position_not_in_open_positions(self, tmp_path):
        log = tmp_path / "paper_trades.jsonl"
        log.write_text(
            _open_record("m1", 5.0, 0.5) + "\n" +
            _close_record("m1", 5.0, 0.5, 0.8) + "\n"
        )
        trader = _make_trader(log, tmp_path / "session.json")
        assert "m1" not in trader.positions

    def test_malformed_lines_are_skipped(self, tmp_path):
        log = tmp_path / "paper_trades.jsonl"
        log.write_text(
            "not valid json\n" +
            _open_record("m1", 5.0, 0.5) + "\n" +
            "{ broken }\n"
        )
        trader = _make_trader(log, tmp_path / "session.json")
        assert trader.balance == pytest.approx(_STARTING_BALANCE - 5.0)
        assert "m1" in trader.positions


# ===========================================================================
# #6  Session P&L persistence across restarts
# ===========================================================================

class TestSessionPnLPersistence:
    """
    PaperTrader persists today's session P&L to logs/session.json.
    On restart, it's restored only if the date matches today.
    The original bug: session_pnl always reset to 0 on restart,
    allowing the daily loss limit to be bypassed by restarting.
    """

    def test_session_pnl_restored_same_day(self, tmp_path):
        today = datetime.now(timezone.utc).date().isoformat()
        session = tmp_path / "session.json"
        session.write_text(json.dumps({"date": today, "session_pnl": -7.50}))

        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")

        trader = _make_trader(log, session)
        assert trader.session_pnl == pytest.approx(-7.50)

    def test_session_pnl_not_restored_different_date(self, tmp_path):
        session = tmp_path / "session.json"
        session.write_text(json.dumps({"date": "2020-01-01", "session_pnl": -7.50}))

        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")

        trader = _make_trader(log, session)
        assert trader.session_pnl == pytest.approx(0.0)

    def test_session_pnl_zero_when_file_absent(self, tmp_path):
        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")

        trader = _make_trader(log, tmp_path / "no_session.json")
        assert trader.session_pnl == pytest.approx(0.0)

    def test_halted_when_session_pnl_at_limit(self, tmp_path):
        """Daily loss limit -$10 must trigger halted=True on restore."""
        today = datetime.now(timezone.utc).date().isoformat()
        session = tmp_path / "session.json"
        session.write_text(json.dumps({"date": today, "session_pnl": -10.0}))

        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")

        trader = _make_trader(log, session)
        assert trader.halted is True

    def test_halted_when_session_pnl_below_limit(self, tmp_path):
        today = datetime.now(timezone.utc).date().isoformat()
        session = tmp_path / "session.json"
        session.write_text(json.dumps({"date": today, "session_pnl": -15.0}))

        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")

        trader = _make_trader(log, session)
        assert trader.halted is True

    def test_not_halted_when_pnl_just_above_limit(self, tmp_path):
        today = datetime.now(timezone.utc).date().isoformat()
        session = tmp_path / "session.json"
        session.write_text(json.dumps({"date": today, "session_pnl": -9.99}))

        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")

        trader = _make_trader(log, session)
        assert trader.halted is False

    def test_malformed_session_file_treated_as_no_file(self, tmp_path):
        session = tmp_path / "session.json"
        session.write_text("not valid json {{{")

        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")

        trader = _make_trader(log, session)
        assert trader.session_pnl == pytest.approx(0.0)

    def test_positive_session_pnl_restored(self, tmp_path):
        today = datetime.now(timezone.utc).date().isoformat()
        session = tmp_path / "session.json"
        session.write_text(json.dumps({"date": today, "session_pnl": 12.34}))

        log = tmp_path / "paper_trades.jsonl"
        log.write_text("")

        trader = _make_trader(log, session)
        assert trader.session_pnl == pytest.approx(12.34)
