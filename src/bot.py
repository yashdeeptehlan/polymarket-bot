"""
bot.py

Main entry point and orchestrator for the Polymarket trading bot.
Responsible for:
  - Loading config from .env
  - Wiring together MarketScanner → SignalEngine → PaperTrader (or live trader)
  - Running the async event loop
  - Graceful shutdown on SIGINT / SIGTERM

Usage:
    python -m src.bot
    # or
    python src/bot.py
"""

import asyncio
import os
import signal
import sys
from loguru import logger
from dotenv import load_dotenv

from .scanner import MarketScanner
from .signals import SignalEngine
from .paper_trade import PaperTrader


def configure_logging():
    log_level = os.getenv("LOG_LEVEL", "INFO")
    logger.remove()
    logger.add(sys.stderr, level=log_level)
    logger.add("logs/bot.log", level=log_level, rotation="10 MB", retention="7 days")


class Bot:
    def __init__(self):
        self.scanner = MarketScanner()
        self.signal_engine = SignalEngine()
        self.paper_trader = PaperTrader()
        self.is_paper = os.getenv("PAPER_TRADE", "true").lower() == "true"
        self._running = True

    async def on_markets(self, markets: list[dict]) -> None:
        """Called by the scanner each cycle with a fresh list of candidate markets."""
        signals = await self.signal_engine.evaluate_all(markets)
        for signal in signals:
            if self.is_paper:
                await self.paper_trader.execute(signal)
            else:
                # TODO: replace with live order execution
                logger.warning("Live trading not yet implemented.")

        if self.is_paper:
            logger.info(f"Portfolio: {self.paper_trader.summary()}")

    async def run(self) -> None:
        mode = "PAPER" if self.is_paper else "LIVE"
        logger.info(f"Bot starting in {mode} mode")
        await self.scanner.run(self.on_markets)

    def stop(self) -> None:
        logger.info("Shutting down bot...")
        self._running = False


async def main():
    load_dotenv()
    configure_logging()

    bot = Bot()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, bot.stop)

    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
