"""
paper_trade.py

Simulates trade execution without real money.

P&L model (shares-based):
  When you buy YES at price p with size s USDC, you receive s/p shares.
  If the market resolves YES (outcome_price=1.0), each share pays $1.
  profit = (outcome_price - entry_price) * size / entry_price

Daily loss limit:
  If session_pnl drops below -$10, trading is halted for the session.
  session_pnl persists across restarts via logs/session.json (keyed by date).

Entry point: PaperTrader.execute(signal) -> bool
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import aiofiles
from loguru import logger

from .paths import get_data_dir
from .signals import Signal, SignalType


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

@dataclass
class Position:
    market_id: str
    question: str
    signal_type: str        # "YES" or "NO"
    entry_price: float      # price paid per share (weighted avg when averaged down)
    size_usdc: float        # total USDC spent
    shares: float           # total shares held
    opened_at: str          # ISO timestamp of first entry
    end_date: str  = ""     # market end date from Gamma API
    category: str  = ""     # CRYPTO|POLITICS|MACRO|SPORTS|TECH|OTHER


@dataclass
class ClosedTrade:
    market_id: str
    question: str
    signal_type: str
    entry_price: float
    exit_price: float
    size_usdc: float
    shares: float
    pnl: float
    opened_at: str
    closed_at: str
    reason: str    = "RESOLVED"  # "RESOLVED" | "STOP_LOSS" | "EXPIRED"
    category: str  = ""          # CRYPTO|POLITICS|MACRO|SPORTS|TECH|OTHER


# ---------------------------------------------------------------------------
# Trader
# ---------------------------------------------------------------------------

_STARTING_BALANCE = 100.0
_DAILY_LOSS_LIMIT = -10.0


class PaperTrader:
    def __init__(self):
        self.positions: dict[str, Position] = {}   # market_id -> Position
        self.closed_trades: list[ClosedTrade] = []
        self.session_pnl: float = 0.0              # realized P&L this session
        _data = get_data_dir()
        self.trade_log_path = _data / "paper_trades.jsonl"
        self._session_file  = _data / "session.json"

        # Re-entry and averaging-down tracking
        self._last_entry_price: dict[str, float] = {}  # market_id -> last entry price
        self._entry_counts: dict[str, int] = {}        # market_id -> number of open entries
        self._averaging_down = os.getenv("AVERAGING_DOWN", "false").lower() == "true"
        self._max_position_total = float(os.getenv("AVERAGING_DOWN_MAX_TOTAL", "10.0"))

        # Replay full history to restore correct balance and open positions
        self.balance: float = float(os.getenv("PAPER_BALANCE", _STARTING_BALANCE))
        self._load_positions()
        self._load_session_pnl()

    # ------------------------------------------------------------------
    # Persistence — positions
    # ------------------------------------------------------------------

    def _load_positions(self) -> None:
        """
        Replay the full trade log to restore open positions and compute the
        correct running balance (including realized P&L from closed trades).
        A second open event for the same market while still open is treated as
        an averaging-down entry: positions are merged with weighted-avg entry price.
        """
        # Ensure tracking dicts exist (safe when called via __new__ in tests)
        if not hasattr(self, "_last_entry_price"):
            self._last_entry_price = {}
        if not hasattr(self, "_entry_counts"):
            self._entry_counts = {}

        if not self.trade_log_path.exists():
            return

        initial_balance = float(os.getenv("PAPER_BALANCE", _STARTING_BALANCE))
        running_balance = initial_balance
        opened: dict[str, dict] = {}

        with self.trade_log_path.open() as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                mid = record.get("market_id")
                ev  = record.get("event")
                if ev == "open":
                    running_balance -= record["size_usdc"]
                    self._last_entry_price[mid] = record["entry_price"]
                    if mid in opened:
                        # Second entry (averaging down) — merge into weighted avg
                        prev = opened[mid]
                        new_shares   = record["shares"]
                        total_shares = round(prev["shares"] + new_shares, 6)
                        avg_price    = round(
                            (prev["entry_price"] * prev["shares"] + record["entry_price"] * new_shares)
                            / total_shares, 6
                        )
                        opened[mid] = {
                            **prev,
                            "entry_price": avg_price,
                            "size_usdc":   prev["size_usdc"] + record["size_usdc"],
                            "shares":      total_shares,
                        }
                        self._entry_counts[mid] = self._entry_counts.get(mid, 1) + 1
                    else:
                        opened[mid] = record
                        self._entry_counts[mid] = 1
                elif ev == "close":
                    prev_open = opened.pop(mid, None)
                    self._entry_counts.pop(mid, None)
                    # Return stake + realized P&L
                    running_balance += record["size_usdc"] + record["pnl"]
                    # Reconstruct ClosedTrade so closed_trades is populated on startup
                    self.closed_trades.append(ClosedTrade(
                        market_id=mid,
                        question=record.get("question", prev_open.get("question", "") if prev_open else ""),
                        signal_type=record.get("signal_type", prev_open.get("signal_type", "") if prev_open else ""),
                        entry_price=record.get("entry_price", prev_open.get("entry_price", 0.0) if prev_open else 0.0),
                        exit_price=record.get("exit_price", 0.0),
                        size_usdc=record.get("size_usdc", 0.0),
                        shares=record.get("shares", prev_open.get("shares", 0.0) if prev_open else 0.0),
                        pnl=record.get("pnl", 0.0),
                        opened_at=record.get("opened_at", prev_open.get("opened_at", "") if prev_open else ""),
                        closed_at=record.get("closed_at", ""),
                        reason=record.get("reason", "RESOLVED"),
                        category=record.get("category", prev_open.get("category", "") if prev_open else ""),
                    ))

        self.balance = running_balance

        for mid, r in opened.items():
            self.positions[mid] = Position(
                market_id=r["market_id"],
                question=r["question"],
                signal_type=r["signal_type"],
                entry_price=r["entry_price"],
                size_usdc=r["size_usdc"],
                shares=r["shares"],
                opened_at=r["opened_at"],
                end_date=r.get("end_date", ""),
                category=r.get("category", ""),
            )

        unexpected_dupes = {mid: n for mid, n in self._entry_counts.items() if n > 2}
        if unexpected_dupes:
            logger.warning(
                f"[PaperTrader] {len(unexpected_dupes)} market(s) with >2 open entries "
                f"(max is 2): {list(unexpected_dupes.keys())}"
            )

        if self.positions:
            logger.info(
                f"[PaperTrader] Restored {len(self.positions)} open position(s). "
                f"Balance: ${self.balance:.2f} (initial: ${initial_balance:.2f})"
            )

    # ------------------------------------------------------------------
    # Persistence — session P&L
    # ------------------------------------------------------------------

    def _load_session_pnl(self) -> None:
        """Restore today's session P&L from disk if the date matches."""
        if not self._session_file.exists():
            return
        try:
            data = json.loads(self._session_file.read_text())
            today = datetime.now(timezone.utc).date().isoformat()
            if data.get("date") == today:
                self.session_pnl = float(data.get("session_pnl", 0.0))
                if self.session_pnl != 0:
                    logger.info(
                        f"[PaperTrader] Restored session P&L: "
                        f"${self.session_pnl:.4f} (date: {today})"
                    )
        except (json.JSONDecodeError, KeyError, ValueError, OSError):
            pass

    def _save_session_pnl(self) -> None:
        """Persist today's session P&L to disk."""
        today = datetime.now(timezone.utc).date().isoformat()
        try:
            self._session_file.write_text(
                json.dumps({"date": today, "session_pnl": self.session_pnl})
            )
        except OSError as exc:
            logger.warning(f"[PaperTrader] Failed to save session P&L: {exc}")

    # ------------------------------------------------------------------
    # Guards
    # ------------------------------------------------------------------

    @property
    def halted(self) -> bool:
        """True when the daily loss limit has been breached."""
        return self.session_pnl <= _DAILY_LOSS_LIMIT

    def can_reenter(self, market_id: str, current_price: float) -> bool:
        """True if this market has never been traded, or price moved >0.03 from last entry."""
        last = self._last_entry_price.get(market_id)
        if last is None:
            return True
        return abs(current_price - last) > 0.03

    def _can_trade(self, signal: Signal) -> str | None:
        """Return a rejection reason string, or None if OK to trade (balance/halt/size checks only)."""
        if self.halted:
            return f"daily loss limit reached (session P&L ${self.session_pnl:.2f})"
        if signal.recommended_size <= 0:
            return "recommended size is zero (e.g. CONFLICT tier not traded)"
        if signal.recommended_size > self.balance:
            return f"insufficient balance (${self.balance:.2f} < ${signal.recommended_size:.2f})"
        return None

    def _can_average_down(self, signal: Signal, position: Position) -> str | None:
        """Return a rejection reason, or None if averaging down is allowed."""
        if self._entry_counts.get(signal.market_id, 1) >= 2:
            return "max entries (2) already reached"
        # Price must have moved in our favour by >0.05
        if signal.signal_type.value == "YES":
            improvement = position.entry_price - signal.market_price  # lower YES is better
        else:
            improvement = signal.market_price - position.entry_price  # higher NO (lower YES) is better
        if improvement <= 0.05:
            return f"price improvement {improvement:.3f} <= 0.05 required"
        # End date must be >5 days away
        if position.end_date:
            try:
                end_dt = datetime.fromisoformat(position.end_date.replace("Z", "+00:00"))
                days_left = (end_dt - datetime.now(timezone.utc)).total_seconds() / 86_400
                if days_left <= 5:
                    return f"end date too close ({days_left:.1f}d, need >5)"
            except ValueError:
                pass
        # Total position must stay within max
        if position.size_usdc + signal.recommended_size > self._max_position_total:
            return (
                f"would exceed max ${self._max_position_total:.0f} total "
                f"(current ${position.size_usdc:.2f})"
            )
        # Thesis must still be confirmed (not CONFLICT)
        from .signals import Confidence
        if signal.confidence == Confidence.CONFLICT:
            return "thesis contradicted (CONFLICT confidence)"
        return None

    # ------------------------------------------------------------------
    # Execute
    # ------------------------------------------------------------------

    async def execute(self, signal: Signal) -> bool:
        """
        Simulate buying the signalled outcome at market_price.
        Returns True if the trade was placed, False if rejected.
        If a position already exists and AVERAGING_DOWN=true, executes a second entry
        with weighted-average price update.
        """
        rejection = self._can_trade(signal)
        if rejection:
            logger.debug(f"[{signal.market_id}] trade skipped — {rejection}")
            return False

        # Handle existing position: averaging down or hard reject
        if signal.market_id in self.positions:
            if not self._averaging_down:
                logger.debug(f"[{signal.market_id}] trade skipped — already have an open position")
                return False
            avg_rejection = self._can_average_down(signal, self.positions[signal.market_id])
            if avg_rejection:
                logger.debug(f"[{signal.market_id}] avg-down skipped — {avg_rejection}")
                return False
            return await self._execute_average_down(signal)

        size = signal.recommended_size
        entry_price = signal.market_price
        shares = round(size / entry_price, 6)
        now = datetime.now(timezone.utc).isoformat()

        position = Position(
            market_id=signal.market_id,
            question=signal.question,
            signal_type=signal.signal_type.value,
            entry_price=entry_price,
            size_usdc=size,
            shares=shares,
            opened_at=now,
            end_date=getattr(signal, "end_date", ""),
            category=getattr(signal, "category", ""),
        )
        self.positions[signal.market_id] = position
        self.balance -= size
        self._last_entry_price[signal.market_id] = entry_price
        self._entry_counts[signal.market_id] = 1

        logger.info(
            f"[PAPER] OPEN  BUY {signal.signal_type.value:<3} "
            f"| ${size:.2f} @ {entry_price:.3f} "
            f"| {shares:.4f} shares "
            f"| {signal.question[:50]}"
        )

        await self._log_trade({
            "event": "open",
            **asdict(position),
        })
        return True

    async def _execute_average_down(self, signal: Signal) -> bool:
        """Add a second entry to an existing position via weighted-average merge."""
        position    = self.positions[signal.market_id]
        size        = signal.recommended_size
        entry_price = signal.market_price
        new_shares  = round(size / entry_price, 6)

        total_shares = round(position.shares + new_shares, 6)
        avg_entry    = round(
            (position.entry_price * position.shares + entry_price * new_shares) / total_shares, 6
        )

        position.entry_price = avg_entry
        position.shares      = total_shares
        position.size_usdc   = round(position.size_usdc + size, 4)
        self.balance        -= size
        self._last_entry_price[signal.market_id] = entry_price
        self._entry_counts[signal.market_id] = self._entry_counts.get(signal.market_id, 1) + 1

        logger.info(
            f"[PAPER] AVG-DN BUY {signal.signal_type.value:<3} "
            f"| ${size:.2f} @ {entry_price:.3f} "
            f"| avg_entry={avg_entry:.3f} total_shares={total_shares:.4f} "
            f"| {signal.question[:45]}"
        )

        await self._log_trade({
            "event":       "open",
            "market_id":   signal.market_id,
            "question":    signal.question,
            "signal_type": signal.signal_type.value,
            "entry_price": entry_price,
            "size_usdc":   size,
            "shares":      new_shares,
            "opened_at":   datetime.now(timezone.utc).isoformat(),
            "end_date":    getattr(signal, "end_date", ""),
            "category":    getattr(signal, "category", ""),
            "avg_down":    True,
        })
        return True

    # ------------------------------------------------------------------
    # Close
    # ------------------------------------------------------------------

    async def close_position(
        self, market_id: str, outcome_price: float, reason: str = "RESOLVED"
    ) -> float | None:
        """
        Settle a position at outcome_price (0.0 = lost, 1.0 = won, or anywhere between).
        Returns realized P&L, or None if the market_id isn't open.

        reason: "RESOLVED" (resolution threshold hit) | "STOP_LOSS" | "EXPIRED"

        P&L formula:
            profit = (outcome_price - entry_price) * size / entry_price
                   = (outcome_price - entry_price) * shares
        """
        position = self.positions.pop(market_id, None)
        if position is None:
            logger.warning(f"close_position called for unknown market_id={market_id}")
            return None

        pnl = round(
            (outcome_price - position.entry_price) * position.shares, 4
        )
        now = datetime.now(timezone.utc).isoformat()

        # Return the original USDC stake plus profit (stake is already deducted)
        self.balance += position.size_usdc + pnl
        self.session_pnl += pnl
        self._save_session_pnl()

        self._entry_counts.pop(market_id, None)  # reset on close

        closed = ClosedTrade(
            market_id=position.market_id,
            question=position.question,
            signal_type=position.signal_type,
            entry_price=position.entry_price,
            exit_price=outcome_price,
            size_usdc=position.size_usdc,
            shares=position.shares,
            pnl=pnl,
            opened_at=position.opened_at,
            closed_at=now,
            reason=reason,
            category=position.category,
        )
        self.closed_trades.append(closed)

        emoji = "+" if pnl >= 0 else ""
        logger.info(
            f"[PAPER] CLOSE BUY {position.signal_type:<3} "
            f"| exit {outcome_price:.3f} "
            f"| P&L {emoji}${pnl:.4f} "
            f"| session {'+' if self.session_pnl >= 0 else ''}${self.session_pnl:.4f} "
            f"| {position.question[:45]}"
        )

        if self.halted:
            logger.warning(
                f"[PAPER] Daily loss limit hit — trading halted "
                f"(session P&L ${self.session_pnl:.2f})"
            )

        await self._log_trade({
            "event": "close",
            **asdict(closed),
        })
        return pnl

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------

    async def _log_trade(self, record: dict) -> None:
        """Append a trade record to the JSONL log file."""
        record["timestamp"] = datetime.now(timezone.utc).isoformat()
        async with aiofiles.open(self.trade_log_path, "a") as f:
            await f.write(json.dumps(record) + "\n")

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    def print_portfolio(self) -> None:
        """Pretty-print open positions and session summary to console."""
        total_open_value = sum(p.size_usdc for p in self.positions.values())
        realized = sum(t.pnl for t in self.closed_trades)

        print(f"\n{'═' * 64}")
        print(f"  PAPER PORTFOLIO  —  {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
        print(f"{'═' * 64}")
        print(f"  Balance       : ${self.balance:>8.2f}  (starting ${_STARTING_BALANCE:.2f})")
        print(f"  Open value    : ${total_open_value:>8.2f}  ({len(self.positions)} position(s))")
        print(f"  Realized P&L  : ${realized:>+8.4f}")
        print(f"  Session P&L   : ${self.session_pnl:>+8.4f}")
        print(f"  Trades closed : {len(self.closed_trades)}")
        print(f"  Loss limit    : {'HALTED' if self.halted else 'OK'}")

        if self.positions:
            print(f"\n  {'MARKET':<50} {'SIDE':<4} {'ENTRY':>6} {'SIZE':>6}")
            print(f"  {'─' * 50} {'─' * 4} {'─' * 6} {'─' * 6}")
            for p in self.positions.values():
                print(
                    f"  {p.question[:50]:<50} {p.signal_type:<4} "
                    f"{p.entry_price:>6.3f} ${p.size_usdc:>5.2f}"
                )
        print(f"{'═' * 64}\n")

    def summary(self) -> dict:
        """Return a compact snapshot (used by bot.py each cycle)."""
        return {
            "balance_usdc": round(self.balance, 2),
            "open_positions": len(self.positions),
            "session_pnl": round(self.session_pnl, 4),
            "closed_trades": len(self.closed_trades),
            "halted": self.halted,
        }
