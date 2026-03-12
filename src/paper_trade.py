"""
paper_trade.py

Simulates trade execution without real money.
Responsible for:
  - Maintaining an in-memory (and optionally file-persisted) portfolio
  - Recording simulated fills at signal price
  - Tracking open positions, P&L, and trade history
  - Logging results to logs/paper_trades.jsonl

Entry point: PaperTrader.execute(signal: Signal) -> None
"""

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import aiofiles
from loguru import logger

from .signals import Signal


class PaperTrader:
    def __init__(self):
        self.balance = float(os.getenv("MAX_POSITION_SIZE", 100)) * 10  # starting USDC
        self.positions: dict[str, dict] = {}  # market_id -> position
        self.trade_log_path = Path("logs/paper_trades.jsonl")
        self.trade_log_path.parent.mkdir(exist_ok=True)

    async def execute(self, signal: Signal) -> None:
        """Simulate placing an order for the given signal."""
        raise NotImplementedError

    async def close_position(self, market_id: str, settlement_price: float) -> None:
        """Settle a position at the given price and log the realized P&L."""
        raise NotImplementedError

    async def _log_trade(self, record: dict) -> None:
        """Append a trade record to the JSONL log file."""
        record["timestamp"] = datetime.now(timezone.utc).isoformat()
        async with aiofiles.open(self.trade_log_path, "a") as f:
            await f.write(json.dumps(record) + "\n")

    def summary(self) -> dict:
        """Return a snapshot of current balance and open positions."""
        return {
            "balance_usdc": round(self.balance, 2),
            "open_positions": len(self.positions),
            "positions": self.positions,
        }
