"""
bot.py

Main entry point and orchestrator for the Polymarket trading bot.
Responsible for:
  - Loading config from .env
  - Wiring MarketScanner → SignalEngine → PaperTrader (or live trader)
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

from dotenv import load_dotenv
from loguru import logger

from .paper_trade import PaperTrader
from .scanner import MarketScanner
from .signals import SignalEngine


def configure_logging() -> None:
    log_level = os.getenv("LOG_LEVEL", "INFO")
    logger.remove()
    logger.add(sys.stderr, level=log_level, colorize=True)
    logger.add(
        "logs/bot.log",
        level=log_level,
        rotation="10 MB",
        retention="7 days",
        enqueue=True,       # safe for async contexts
    )


class Bot:
    def __init__(self):
        self.scanner = MarketScanner()
        self.signal_engine = SignalEngine()   # synchronous — no await needed
        self.paper_trader = PaperTrader()
        self.is_paper = os.getenv("PAPER_TRADE", "true").lower() == "true"
        self._stop_event = asyncio.Event()

    # ------------------------------------------------------------------
    # Core pipeline — called by scanner each cycle
    # ------------------------------------------------------------------

    async def on_markets(self, markets: list[dict]) -> None:
        if self.paper_trader.halted:
            logger.warning("[Bot] Daily loss limit active — skipping signal evaluation.")
            return

        # evaluate_all is async (fetches BTC spot price for confidence enrichment)
        signals = await self.signal_engine.evaluate_all(markets)

        if not signals:
            logger.info("[Bot] No actionable signals this cycle.")
            return

        self.signal_engine.print_signals(signals[:5])  # show top 5 in console

        placed = 0
        for sig in signals:
            if self.paper_trader.halted:
                logger.warning("[Bot] Loss limit hit mid-cycle — stopping executions.")
                break
            if self.is_paper:
                ok = await self.paper_trader.execute(sig)
                if ok:
                    placed += 1
            else:
                # TODO: replace with live CLOB order execution
                logger.warning("Live trading not yet implemented.")

        logger.info(f"[Bot] Cycle complete — {placed}/{len(signals)} signals placed.")
        self.paper_trader.print_portfolio()

    # ------------------------------------------------------------------
    # Run loop
    # ------------------------------------------------------------------

    async def run(self) -> None:
        mode = "PAPER" if self.is_paper else "LIVE"
        logger.info(f"[Bot] Starting in {mode} mode.")

        # Run scanner in a task so we can cancel it cleanly on shutdown
        scanner_task = asyncio.create_task(
            self.scanner.run(self.on_markets),
            name="scanner",
        )

        # Wait until stop() is called (SIGINT / SIGTERM)
        await self._stop_event.wait()

        logger.info("[Bot] Stop signal received — cancelling scanner...")
        scanner_task.cancel()
        try:
            await scanner_task
        except asyncio.CancelledError:
            pass

        # Print final portfolio before exit
        self.paper_trader.print_portfolio()
        logger.info("[Bot] Shutdown complete.")

    def stop(self) -> None:
        logger.info("[Bot] Shutdown requested.")
        self._stop_event.set()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main() -> None:
    load_dotenv()
    configure_logging()

    bot = Bot()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, bot.stop)

    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())
