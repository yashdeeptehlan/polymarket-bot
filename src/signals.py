"""
signals.py

Evaluates candidate markets and generates trade signals.
Responsible for:
  - Computing implied probability from order book prices
  - Comparing market price to a fair-value estimate (edge calculation)
  - Generating BUY / SELL / PASS signals with size recommendations

Entry point: SignalEngine.evaluate(market: dict) -> Signal | None
"""

from dataclasses import dataclass
from enum import Enum
import os
from loguru import logger


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass
class Signal:
    market_id: str
    question: str
    side: Side
    outcome: str          # e.g. "Yes" or "No"
    price: float          # current market price (0–1)
    fair_value: float     # model's estimate of true probability
    edge: float           # fair_value - price (positive = value)
    recommended_size: float  # USDC


class SignalEngine:
    def __init__(self):
        self.min_edge = float(os.getenv("MIN_EDGE", 0.03))
        self.max_position_size = float(os.getenv("MAX_POSITION_SIZE", 100))

    async def evaluate(self, market: dict) -> Signal | None:
        """
        Analyze a single market and return a Signal if edge exists,
        or None if the market should be passed.
        """
        raise NotImplementedError

    async def evaluate_all(self, markets: list[dict]) -> list[Signal]:
        """Run evaluate() over a list of markets, returning valid signals only."""
        signals = []
        for market in markets:
            try:
                signal = await self.evaluate(market)
                if signal:
                    logger.info(
                        f"Signal: {signal.side} {signal.outcome} @ {signal.price:.3f} "
                        f"(edge={signal.edge:+.3f}) — {signal.question[:60]}"
                    )
                    signals.append(signal)
            except Exception as e:
                logger.warning(f"Signal error for market {market.get('id')}: {e}")
        return signals
