"""
live_trade.py

Live trading stub — mirrors the PaperTrader interface but places real orders
on the Polymarket CLOB.

STATUS: Structure only. Actual order execution requires:
  1. LIVE_TRADE=true in .env
  2. Valid POLYMARKET_API_KEY, POLYMARKET_API_SECRET, POLYMARKET_API_PASSPHRASE
  3. WALLET_ADDRESS of the trading wallet

When LIVE_TRADE is false (default), execute() logs what it would have done but
places no orders. This lets the full pipeline run with a LiveTrader instance
without spending real money.

Order model:
  - Limit orders at the current best ask (for the outcome we're buying)
  - Size from SIGNAL_SIZING / SIGNAL_SIZE env vars (same as PaperTrader)
  - Positions tracked in logs/live_trades.jsonl (separate from paper log)

Dependencies:
  py-clob-client — Polymarket's official CLOB API client
  Install: pip install py-clob-client
  Docs: https://github.com/Polymarket/py-clob-client

IMPORTANT: This module never calls exchange endpoints in import or __init__.
All CLOB calls are lazy and only reachable when LIVE_TRADE=true.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import aiofiles
from loguru import logger

from .signals import Signal, SignalType


# ---------------------------------------------------------------------------
# Types (mirror paper_trade.py)
# ---------------------------------------------------------------------------

@dataclass
class LivePosition:
    market_id:   str
    question:    str
    signal_type: str        # "YES" or "NO"
    entry_price: float      # fill price per share
    size_usdc:   float      # USDC spent (notional)
    shares:      float      # size_usdc / entry_price
    order_id:    str        # CLOB order ID
    opened_at:   str        # ISO timestamp


@dataclass
class LiveClosedTrade:
    market_id:   str
    question:    str
    signal_type: str
    entry_price: float
    exit_price:  float
    size_usdc:   float
    shares:      float
    pnl:         float
    order_id:    str
    opened_at:   str
    closed_at:   str


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_STARTING_BALANCE = 100.0   # informational only — real balance is on-chain
_DAILY_LOSS_LIMIT = -10.0
_SESSION_FILE     = Path("logs/live_session.json")


# ---------------------------------------------------------------------------
# LiveTrader
# ---------------------------------------------------------------------------

class LiveTrader:
    """
    Drop-in replacement for PaperTrader that places real CLOB orders.

    Interface is identical to PaperTrader so bot.py can swap traders
    without any other changes.

    Execution is fully blocked unless LIVE_TRADE=true and credentials
    are configured.
    """

    def __init__(self):
        self._live_enabled  = os.getenv("LIVE_TRADE", "false").lower() == "true"
        self._api_key       = os.getenv("POLYMARKET_API_KEY", "")
        self._api_secret    = os.getenv("POLYMARKET_API_SECRET", "")
        self._api_passphrase = os.getenv("POLYMARKET_API_PASSPHRASE", "")
        self._wallet        = os.getenv("WALLET_ADDRESS", "")
        self._chain_id      = int(os.getenv("POLYMARKET_CHAIN_ID", "137"))  # Polygon mainnet

        # Position sizing (mirrors SignalEngine)
        self._sizing        = (os.getenv("SIGNAL_SIZING", "flat") or "flat").lower()
        self._size_flat     = float(os.getenv("SIGNAL_SIZE", "5.0"))
        self._size_high     = float(os.getenv("SIGNAL_SIZE_HIGH", "5.0"))
        self._size_medium   = float(os.getenv("SIGNAL_SIZE_MEDIUM", "3.0"))
        self._size_low      = float(os.getenv("SIGNAL_SIZE_LOW", "2.0"))

        self.positions:     dict[str, LivePosition]    = {}
        self.closed_trades: list[LiveClosedTrade]      = []
        self.session_pnl:   float                      = 0.0
        self.balance:       float                      = _STARTING_BALANCE

        self.trade_log_path = Path("logs/live_trades.jsonl")
        self.trade_log_path.parent.mkdir(exist_ok=True)

        self._load_session_pnl()

        if self._live_enabled:
            self._check_credentials()

    # ------------------------------------------------------------------
    # Credentials check
    # ------------------------------------------------------------------

    def _check_credentials(self) -> None:
        missing = [
            name for name, val in [
                ("POLYMARKET_API_KEY",        self._api_key),
                ("POLYMARKET_API_SECRET",     self._api_secret),
                ("POLYMARKET_API_PASSPHRASE", self._api_passphrase),
                ("WALLET_ADDRESS",            self._wallet),
            ]
            if not val
        ]
        if missing:
            logger.error(
                f"[LiveTrader] LIVE_TRADE=true but missing credentials: "
                f"{', '.join(missing)}. Orders will NOT be placed."
            )
            self._live_enabled = False
        else:
            logger.info(
                f"[LiveTrader] Live trading ENABLED. "
                f"Wallet: {self._wallet[:8]}…{self._wallet[-4:]} "
                f"Chain: {self._chain_id}"
            )

    # ------------------------------------------------------------------
    # Session P&L persistence
    # ------------------------------------------------------------------

    def _load_session_pnl(self) -> None:
        if not _SESSION_FILE.exists():
            return
        try:
            data = json.loads(_SESSION_FILE.read_text())
            today = datetime.now(timezone.utc).date().isoformat()
            if data.get("date") == today:
                self.session_pnl = float(data.get("session_pnl", 0.0))
        except (json.JSONDecodeError, KeyError, ValueError, OSError):
            pass

    def _save_session_pnl(self) -> None:
        today = datetime.now(timezone.utc).date().isoformat()
        try:
            _SESSION_FILE.write_text(
                json.dumps({"date": today, "session_pnl": self.session_pnl})
            )
        except OSError as exc:
            logger.warning(f"[LiveTrader] Failed to save session P&L: {exc}")

    # ------------------------------------------------------------------
    # Guards
    # ------------------------------------------------------------------

    @property
    def halted(self) -> bool:
        return self.session_pnl <= _DAILY_LOSS_LIMIT

    def _can_trade(self, signal: Signal) -> str | None:
        if self.halted:
            return f"daily loss limit reached (session P&L ${self.session_pnl:.2f})"
        size = self._size_for_signal(signal)
        if size <= 0:
            return "recommended size is zero (e.g. CONFLICT tier not traded)"
        if signal.market_id in self.positions:
            return "already have an open position in this market"
        return None

    def _size_for_signal(self, signal: Signal) -> float:
        if self._sizing != "confidence":
            return self._size_flat
        from .signals import Confidence
        if signal.confidence == Confidence.CONFLICT:
            return 0.0
        if signal.confidence == Confidence.HIGH:
            return self._size_high
        if signal.confidence == Confidence.MEDIUM:
            return self._size_medium
        if signal.confidence == Confidence.LOW:
            return self._size_low
        return self._size_flat

    # ------------------------------------------------------------------
    # Execute (public interface — mirrors PaperTrader.execute)
    # ------------------------------------------------------------------

    async def execute(self, signal: Signal) -> bool:
        """
        Place a live limit order for the signalled outcome.
        Returns True if the order was placed, False if rejected or skipped.

        When LIVE_TRADE=false, logs intent but does NOT place any order.
        """
        rejection = self._can_trade(signal)
        if rejection:
            logger.debug(f"[{signal.market_id}] live trade skipped — {rejection}")
            return False

        size = self._size_for_signal(signal)

        if not self._live_enabled:
            logger.info(
                f"[LIVE stub] Would place BUY {signal.signal_type.value} "
                f"| ${size:.2f} @ {signal.market_price:.3f} "
                f"| {signal.question[:60]} "
                f"(LIVE_TRADE=false — no order placed)"
            )
            return False

        # --- LIVE EXECUTION PATH ---
        # TODO: Replace stubs below with real py-clob-client calls.
        # Requires py-clob-client installed and credentials configured.
        #
        # Rough implementation sketch:
        #
        #   from py_clob_client.client import ClobClient
        #   from py_clob_client.clob_types import MarketOrderArgs, OrderType
        #
        #   client = ClobClient(
        #       host="https://clob.polymarket.com",
        #       chain_id=self._chain_id,
        #       key=self._api_key,
        #       secret=self._api_secret,
        #       passphrase=self._api_passphrase,
        #   )
        #
        #   # Get the token_id for the outcome we want (YES/NO)
        #   # token_id comes from the market's tokens list in the Gamma API
        #   token_id = await self._get_token_id(signal.market_id, signal.signal_type)
        #
        #   order_args = MarketOrderArgs(
        #       token_id=token_id,
        #       amount=size,   # USDC
        #   )
        #   signed_order = client.create_market_order(order_args)
        #   resp = client.post_order(signed_order, OrderType.FOK)  # Fill-or-Kill
        #   order_id = resp.get("orderID", "")
        #
        # See: https://github.com/Polymarket/py-clob-client

        logger.error(
            "[LiveTrader] execute() reached live path but CLOB integration not yet implemented. "
            "See TODO comments in src/live_trade.py."
        )
        return False

    # ------------------------------------------------------------------
    # Close (public interface — mirrors PaperTrader.close_position)
    # ------------------------------------------------------------------

    async def close_position(self, market_id: str, outcome_price: float) -> float | None:
        """
        Settle a live position. Returns realized P&L or None if not found.

        When LIVE_TRADE=false, logs intent but places no order.

        TODO: Replace stub with CLOB sell order.
        """
        position = self.positions.pop(market_id, None)
        if position is None:
            logger.warning(f"[LiveTrader] close_position: unknown market_id={market_id}")
            return None

        pnl = round((outcome_price - position.entry_price) * position.shares, 4)
        now = datetime.now(timezone.utc).isoformat()

        self.session_pnl += pnl
        self._save_session_pnl()

        if not self._live_enabled:
            logger.info(
                f"[LIVE stub] Would close BUY {position.signal_type} "
                f"| exit {outcome_price:.3f} | P&L ${pnl:+.4f} "
                f"| {position.question[:50]} (LIVE_TRADE=false — no order placed)"
            )
        else:
            # TODO: Place sell/close order via CLOB client
            logger.error(
                "[LiveTrader] close_position() reached live path but CLOB integration "
                "not yet implemented. See TODO comments in src/live_trade.py."
            )

        if self.halted:
            logger.warning(
                f"[LiveTrader] Daily loss limit hit — trading halted "
                f"(session P&L ${self.session_pnl:.2f})"
            )

        closed = LiveClosedTrade(
            market_id=position.market_id,
            question=position.question,
            signal_type=position.signal_type,
            entry_price=position.entry_price,
            exit_price=outcome_price,
            size_usdc=position.size_usdc,
            shares=position.shares,
            pnl=pnl,
            order_id=position.order_id,
            opened_at=position.opened_at,
            closed_at=now,
        )
        self.closed_trades.append(closed)
        await self._log_trade({"event": "close", **asdict(closed)})
        return pnl

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------

    async def _log_trade(self, record: dict) -> None:
        record["timestamp"] = datetime.now(timezone.utc).isoformat()
        async with aiofiles.open(self.trade_log_path, "a") as f:
            await f.write(json.dumps(record) + "\n")

    # ------------------------------------------------------------------
    # Summary (mirrors PaperTrader.summary)
    # ------------------------------------------------------------------

    def summary(self) -> dict:
        return {
            "balance_usdc":  round(self.balance, 2),
            "open_positions": len(self.positions),
            "session_pnl":   round(self.session_pnl, 4),
            "closed_trades": len(self.closed_trades),
            "halted":        self.halted,
            "live_enabled":  self._live_enabled,
        }
