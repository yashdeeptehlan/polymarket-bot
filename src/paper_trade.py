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
    entry_price: float      # price paid per share
    size_usdc: float        # USDC spent
    shares: float           # size_usdc / entry_price
    opened_at: str          # ISO timestamp
    end_date: str = ""      # market end date from Gamma API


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
    reason: str = "RESOLVED"  # "RESOLVED" | "STOP_LOSS" | "EXPIRED"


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
        """
        if not self.trade_log_path.exists():
            return

        initial_balance = float(os.getenv("PAPER_BALANCE", _STARTING_BALANCE))
        running_balance = initial_balance
        opened: dict[str, dict] = {}
        open_counts: dict[str, int] = {}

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
                    opened[mid] = record
                    open_counts[mid] = open_counts.get(mid, 0) + 1
                    running_balance -= record["size_usdc"]
                elif ev == "close":
                    opened.pop(mid, None)
                    open_counts.pop(mid, None)
                    # Return stake + realized P&L
                    running_balance += record["size_usdc"] + record["pnl"]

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
            )

        dupes = {mid: n for mid, n in open_counts.items() if n > 1}
        if dupes:
            logger.warning(
                f"[PaperTrader] {len(dupes)} market(s) with duplicate open events "
                f"(duplicate guard missed): {list(dupes.keys())}"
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

    def _can_trade(self, signal: Signal) -> str | None:
        """Return a rejection reason string, or None if OK to trade."""
        if self.halted:
            return f"daily loss limit reached (session P&L ${self.session_pnl:.2f})"
        if signal.recommended_size <= 0:
            return "recommended size is zero (e.g. CONFLICT tier not traded)"
        if signal.market_id in self.positions:
            return "already have an open position in this market"
        if signal.recommended_size > self.balance:
            return f"insufficient balance (${self.balance:.2f} < ${signal.recommended_size:.2f})"
        return None

    # ------------------------------------------------------------------
    # Execute
    # ------------------------------------------------------------------

    async def execute(self, signal: Signal) -> bool:
        """
        Simulate buying the signalled outcome at market_price.
        Returns True if the trade was placed, False if rejected.
        """
        rejection = self._can_trade(signal)
        if rejection:
            logger.debug(f"[{signal.market_id}] trade skipped — {rejection}")
            return False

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
        )
        self.positions[signal.market_id] = position
        self.balance -= size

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
