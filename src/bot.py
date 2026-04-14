"""
bot.py

Main entry point and orchestrator for the Polymarket trading bot.

Modes:
  OBSERVE (default, PAPER_TRADE=false) — runs the full pipeline every
    CYCLE_INTERVAL_MINUTES, logs signals to logs/signal_history.jsonl,
    prints a cycle summary. No trades are placed.

  PAPER  (PAPER_TRADE=true) — same pipeline but also executes signals
    through PaperTrader and auto-closes resolved positions each cycle.

Scheduler:
  - Runs cycle 1 immediately on startup
  - Waits CYCLE_INTERVAL_MINUTES (default 30) between cycle START times
  - Graceful shutdown on SIGINT / SIGTERM: finishes the current cycle,
    then exits cleanly

Usage:
    python -m src.bot
"""

import asyncio
import json
import os
import signal
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import aiofiles
import aiohttp
from dotenv import load_dotenv
from loguru import logger

from .internal_server import InternalServer
from .live_trade import LiveTrader
from .news_fetcher import NewsFetcher
from .notifier import send_cycle_summary, send_signal_alert, send_stop_loss_alert, send_trade_alert
from .paper_trade import PaperTrader
from .paths import get_data_dir
from .scanner import MarketScanner
from .signals import Confidence, Signal, SignalEngine
from .state_store import StateStore

_SIGNAL_HISTORY_MAX_LINES = 1000   # rotate when exceeding (keeps last N lines)


def _signal_history_path() -> Path:
    return get_data_dir() / "signal_history.jsonl"
_GAMMA_BASE     = "https://gamma-api.polymarket.com"
_CLOSE_YES_THRESH = 0.95   # close YES positions when yes_price reaches this
_CLOSE_NO_THRESH  = 0.05   # close NO positions when yes_price drops to this


def configure_logging() -> None:
    log_level = os.getenv("LOG_LEVEL", "INFO")
    logger.remove()
    logger.add(sys.stderr, level=log_level, colorize=True)
    logger.add(
        "logs/bot.log",
        level=log_level,
        rotation="10 MB",
        retention="7 days",
        enqueue=True,
    )


# ---------------------------------------------------------------------------
# Signal history log
# ---------------------------------------------------------------------------

def _rotate_signal_history_if_needed() -> None:
    """If signal_history.jsonl exceeds max lines, keep only the last N lines."""
    p = _signal_history_path()
    if not p.exists():
        return
    try:
        lines = p.read_text().strip().splitlines()
        if len(lines) <= _SIGNAL_HISTORY_MAX_LINES:
            return
        kept = lines[-_SIGNAL_HISTORY_MAX_LINES:]
        p.write_text("\n".join(kept) + "\n")
        logger.info(f"[Bot] Rotated signal_history.jsonl: kept last {_SIGNAL_HISTORY_MAX_LINES} of {len(lines)} lines")
    except OSError as exc:
        logger.warning(f"[Bot] Failed to rotate signal_history: {exc}")


async def _append_signal_history(
    cycle: int, timestamp: str, signals: list[Signal], market_count: int
) -> None:
    """Append one cycle's top signals to signal_history.jsonl. Rotates file if over max lines."""
    p = _signal_history_path()
    p.parent.mkdir(exist_ok=True)
    _rotate_signal_history_if_needed()
    record = {
        "cycle":        cycle,
        "timestamp":    timestamp,
        "market_count": market_count,
        "signal_count": len(signals),
        "signals": [
            {
                "market_id":       s.market_id,
                "question":        s.question,
                "signal_type":     s.signal_type.value,
                "yes_price":       s.yes_price,
                "no_price":        s.no_price,
                "edge":            s.edge,
                "confidence":      s.confidence.value,
                "price_vs_target": s.price_vs_target,
                "confidence_reason": s.confidence_reason,
                "end_date":        s.end_date,
                "end_date_days":   s.end_date_days,
                "category":        s.category,
            }
            for s in signals
        ],
    }
    async with aiofiles.open(p, "a") as f:
        await f.write(json.dumps(record) + "\n")


# ---------------------------------------------------------------------------
# Bot
# ---------------------------------------------------------------------------

class Bot:
    def __init__(self):
        self._cycle_interval           = int(os.getenv("CYCLE_INTERVAL_MINUTES", 30))
        self._position_check_interval  = int(os.getenv("POSITION_CHECK_INTERVAL_MINUTES", 5))
        self._paper_mode               = os.getenv("PAPER_TRADE", "true").lower() == "true"
        self._live_mode                = os.getenv("LIVE_TRADE", "false").lower() == "true"
        self._stop_loss_threshold      = float(os.getenv("STOP_LOSS_THRESHOLD", "0.25"))
        self._blocked_categories       = {
            c.strip().upper()
            for c in os.getenv("BLOCKED_CATEGORIES", "POLITICS,OTHER").split(",")
            if c.strip()
        }
        self._averaging_down_enabled   = os.getenv("AVERAGING_DOWN", "false").lower() == "true"
        self.scanner         = MarketScanner()
        self.signal_engine   = SignalEngine()
        self.news_fetcher    = NewsFetcher()
        # Select trader: live (gated by LIVE_TRADE=true) or paper (default)
        self.trader: PaperTrader | LiveTrader = (
            LiveTrader() if self._live_mode else PaperTrader()
        )
        # paper_trader alias kept for backward-compat with _close_resolved_positions
        self.paper_trader = self.trader
        self._stop_event  = asyncio.Event()
        self._cycle       = 0

        # Internal state: shared dict read by InternalServer, written after each cycle
        self._internal_state: dict = {}
        self._store  = StateStore()
        self._server = InternalServer(self._internal_state)

        # Pre-populate signals/health from SQLite (last cycle's data)
        data_dir = get_data_dir()
        logger.info(f"[Bot] Data directory: {data_dir}")
        for key in ("signals", "health"):
            saved = self._store.get(key)
            if saved:
                self._internal_state[key] = saved

        # Portfolio: always build from the trader's freshly-replayed JSONL state
        # (not SQLite, which only holds the last cycle's snapshot and loses closed
        # trades that happened before the most recent cycle write).
        port_snap = self._snapshot_portfolio()
        self._internal_state["portfolio"] = port_snap
        logger.info(
            f"[Bot] Startup portfolio: {len(self.trader.positions)} open, "
            f"{len(self.trader.closed_trades)} closed trades loaded from JSONL"
        )

    # ------------------------------------------------------------------
    # Auto-close resolved positions
    # ------------------------------------------------------------------

    async def _close_resolved_positions(self) -> int:
        """
        For each open paper position, fetch the current yes_price from the
        Gamma API and check two conditions:

        1. Resolution threshold (reason="RESOLVED"):
           - YES position: yes_price >= _CLOSE_YES_THRESH → close at yes_price
           - NO  position: yes_price <= _CLOSE_NO_THRESH  → close at (1-yes_price)

        2. Stop-loss (reason="STOP_LOSS"), only if not already resolved:
           - YES: yes_price dropped >= _stop_loss_threshold below entry
             i.e. yes_price < entry_price - threshold
           - NO:  yes_price rose >= _stop_loss_threshold above its entry level
             i.e. yes_price > (1 - entry_price) + threshold
             (entry_price for NO is the no_price at entry; 1-entry_price is yes at entry)

        Returns the total number of positions closed this cycle.
        """
        if not self.paper_trader.positions:
            return 0

        closed_count = 0
        sl = self._stop_loss_threshold
        timeout = aiohttp.ClientTimeout(total=10)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            for market_id, position in list(self.paper_trader.positions.items()):
                try:
                    url = f"{_GAMMA_BASE}/markets/{market_id}"
                    async with session.get(url) as resp:
                        if resp.status == 404:
                            logger.warning(f"[auto-close] Market {market_id} not found (404)")
                            continue
                        resp.raise_for_status()
                        data = await resp.json()

                    raw_prices = data.get("outcomePrices", [])
                    if isinstance(raw_prices, str):
                        import json as _json
                        raw_prices = _json.loads(raw_prices)
                    if not isinstance(raw_prices, list) or len(raw_prices) < 1:
                        continue

                    yes_price = float(raw_prices[0])
                    resolved = False

                    # ── 1. Resolution threshold ────────────────────────────
                    if position.signal_type == "YES" and yes_price >= _CLOSE_YES_THRESH:
                        outcome_price = yes_price
                        logger.info(
                            f"[auto-close] YES resolved "
                            f"(yes={yes_price:.3f} >= {_CLOSE_YES_THRESH}): "
                            f"{position.question[:60]}"
                        )
                        pnl = await self.paper_trader.close_position(
                            market_id, outcome_price, reason="RESOLVED"
                        )
                        if pnl is not None:
                            closed_count += 1
                            resolved = True

                    elif position.signal_type == "NO" and yes_price <= _CLOSE_NO_THRESH:
                        outcome_price = round(1.0 - yes_price, 6)
                        logger.info(
                            f"[auto-close] NO resolved "
                            f"(yes={yes_price:.3f} <= {_CLOSE_NO_THRESH}, "
                            f"no={outcome_price:.3f}): {position.question[:60]}"
                        )
                        pnl = await self.paper_trader.close_position(
                            market_id, outcome_price, reason="RESOLVED"
                        )
                        if pnl is not None:
                            closed_count += 1
                            resolved = True

                    # ── 2. Stop-loss (only if not resolved above) ──────────
                    if not resolved:
                        if position.signal_type == "YES":
                            # YES losing: yes_price dropped below entry by >= threshold
                            if yes_price < position.entry_price - sl:
                                pnl = await self.paper_trader.close_position(
                                    market_id, yes_price, reason="STOP_LOSS"
                                )
                                if pnl is not None:
                                    closed_count += 1
                                    logger.warning(
                                        f"[stop-loss] YES closed "
                                        f"entry={position.entry_price:.3f} "
                                        f"current={yes_price:.3f} "
                                        f"loss={pnl:+.4f}: {position.question[:50]}"
                                    )
                                    await send_stop_loss_alert(
                                        position.question, "YES",
                                        position.entry_price, yes_price, pnl,
                                    )
                        elif position.signal_type == "NO":
                            # NO losing: yes_price rose >= threshold above its level at entry
                            # entry_price = no_price at entry; yes_price at entry = 1 - entry_price
                            entry_yes = round(1.0 - position.entry_price, 6)
                            if yes_price > entry_yes + sl:
                                outcome_price = round(1.0 - yes_price, 6)
                                pnl = await self.paper_trader.close_position(
                                    market_id, outcome_price, reason="STOP_LOSS"
                                )
                                if pnl is not None:
                                    closed_count += 1
                                    logger.warning(
                                        f"[stop-loss] NO closed "
                                        f"entry_no={position.entry_price:.3f} "
                                        f"current_no={outcome_price:.3f} "
                                        f"loss={pnl:+.4f}: {position.question[:50]}"
                                    )
                                    await send_stop_loss_alert(
                                        position.question, "NO",
                                        position.entry_price, outcome_price, pnl,
                                    )

                except Exception as exc:
                    logger.warning(f"[auto-close] Failed to check {market_id}: {exc}")

        return closed_count

    # ------------------------------------------------------------------
    # Internal state snapshots (written after each cycle)
    # ------------------------------------------------------------------

    def _snapshot_signals(self, signals: list[Signal], markets: list, ts: str) -> dict:
        return {
            "cycle":        self._cycle,
            "timestamp":    ts,
            "market_count": len(markets),
            "signal_count": len(signals),
            "signals": [
                {
                    "market_id":         s.market_id,
                    "question":          s.question,
                    "signal_type":       s.signal_type.value,
                    "yes_price":         s.yes_price,
                    "no_price":          s.no_price,
                    "market_price":      s.market_price,
                    "edge":              s.edge,
                    "recommended_size":  s.recommended_size,
                    "reason":            s.reason,
                    "confidence":        s.confidence.value,
                    "confidence_reason": s.confidence_reason,
                    "price_vs_target":   s.price_vs_target,
                    "end_date":          s.end_date,
                    "end_date_days":     s.end_date_days,
                    "category":          s.category,
                    "news_headline":     s.news_headline,
                    "news_age_minutes":  s.news_age_minutes,
                }
                for s in signals
            ],
        }

    def _snapshot_portfolio(self, signals: list[Signal] | None = None) -> dict:
        # Build price lookup — prefer live signals, fall back to cached snapshot
        if signals:
            price_map = {
                s.market_id: {"yes_price": s.yes_price, "no_price": s.no_price}
                for s in signals
            }
        else:
            price_map = {
                sig["market_id"]: {"yes_price": sig.get("yes_price"), "no_price": sig.get("no_price")}
                for sig in self._internal_state.get("signals", {}).get("signals", [])
                if sig.get("market_id")
            }
        starting_balance = float(os.getenv("PAPER_BALANCE", 100.0))
        positions_out = []
        for mid, pos in self.trader.positions.items():
            sp  = price_map.get(mid, {})
            cur = sp.get("no_price" if pos.signal_type == "NO" else "yes_price")
            upnl = round((cur - pos.entry_price) * pos.shares, 4) if cur is not None else None
            positions_out.append({
                "market_id":     mid,
                "question":      pos.question,
                "signal_type":   pos.signal_type,
                "entry_price":   pos.entry_price,
                "current_price": cur,
                "upnl":          upnl,
                "size_usdc":     pos.size_usdc,
                "shares":        pos.shares,
                "opened_at":     pos.opened_at,
                "end_date":      pos.end_date,
                "category":      pos.category,
            })
        closed_out = [
            {
                "market_id":   ct.market_id,
                "question":    ct.question,
                "signal_type": ct.signal_type,
                "entry_price": ct.entry_price,
                "exit_price":  ct.exit_price,
                "size_usdc":   ct.size_usdc,
                "pnl":         ct.pnl,
                "reason":      ct.reason,
                "opened_at":   ct.opened_at,
                "closed_at":   ct.closed_at,
                "category":    ct.category,
            }
            for ct in self.trader.closed_trades
        ]
        return {
            "balance":          round(self.trader.balance, 2),
            "starting_balance": starting_balance,
            "open_positions":   len(positions_out),
            "session_pnl":      self.trader.session_pnl,
            "halted":           self.trader.halted,
            "positions":        positions_out,
            "closed_positions": closed_out,
        }

    def _snapshot_health(self, signals: list[Signal], ts: str, n_markets: int) -> dict:
        n_conflict = sum(1 for s in signals if s.confidence == Confidence.CONFLICT)
        n_high     = sum(1 for s in signals if s.confidence == Confidence.HIGH)
        return {
            "status":                "running",
            "cycle":                 self._cycle,
            "last_cycle_at":         ts,
            "market_count":          n_markets,
            "signal_count":          len(signals),
            "conflict_count":        n_conflict,
            "high_count":            n_high,
            "open_positions":        len(self.trader.positions),
            "session_pnl":           self.trader.session_pnl,
            "halted":                self.trader.halted,
            "averaging_down_enabled": self._averaging_down_enabled,
        }

    # ------------------------------------------------------------------
    # One cycle: auto-close → scan → signals → (optionally) trade → log → summary
    # ------------------------------------------------------------------

    async def _run_cycle(self) -> None:
        self._cycle += 1
        cycle_start = datetime.now(timezone.utc)
        ts = cycle_start.isoformat()

        logger.info(f"[Bot] ── Cycle {self._cycle} starting ──")

        # 1. Auto-close any resolved positions (paper mode only)
        auto_closed = 0
        if self._paper_mode:
            auto_closed = await self._close_resolved_positions()

        # 2. Scan markets
        markets = await self.scanner.scan()

        # 3. Fetch recent news (cached; no-op on network failure)
        try:
            news_items = await self.news_fetcher.get_recent_news(max_age_minutes=30)
        except Exception as exc:
            logger.warning(f"[Bot] News fetch failed: {exc}")
            news_items = []

        # 4. Evaluate signals (pass news for optional NEWS_BOOST)
        signals = await self.signal_engine.evaluate_all(
            markets, fetch_prices=True, news_items=news_items
        )

        # 5. Counters for summary line
        n_high       = sum(1 for s in signals if s.confidence == Confidence.HIGH)
        n_news_boost = sum(1 for s in signals if s.confidence == Confidence.NEWS_BOOST)
        n_conflict   = sum(1 for s in signals if s.confidence == Confidence.CONFLICT)
        n_short_term = sum(1 for s in signals if 0 < s.end_date_days <= 7)
        logger.info(
            f"[Bot] Full scan complete: "
            f"{self.scanner.pages_fetched} pages, "
            f"{len(markets):,} markets, "
            f"{len(signals)} signals "
            f"({n_high} HIGH, {n_news_boost} NEWS-BOOSTED, {n_conflict} CONFLICT, "
            f"{n_short_term} SHORT-TERM)"
        )

        # 6. Persist signal history
        await _append_signal_history(self._cycle, ts, signals, len(markets))

        # 7. Trade — HIGH and NEWS_BOOST confidence; no per-cycle cap.
        #    Guards: daily-loss halt + duplicate guard (same market_id already open).
        #    Uses self.trader (PaperTrader or LiveTrader depending on LIVE_TRADE flag)
        placed = 0
        trading_active = (self._paper_mode or self._live_mode) and not self.trader.halted
        if trading_active:
            for sig in signals:
                if self.trader.halted:
                    break
                if sig.confidence not in (Confidence.HIGH, Confidence.NEWS_BOOST):
                    continue
                if sig.category in self._blocked_categories:
                    logger.debug(f"[Bot] Skipping {sig.market_id} — category {sig.category} blocked")
                    continue
                if sig.market_id in self.trader.positions:
                    # Position already open: allow only if averaging down is enabled
                    if not self._averaging_down_enabled:
                        logger.debug(f"[Bot] Skipping {sig.market_id} — position already open")
                        continue
                    # Fall through — execute() validates averaging-down conditions
                if await self.trader.execute(sig):
                    placed += 1
                    await send_trade_alert(
                        sig,
                        side=sig.signal_type.value,
                        price=sig.market_price,
                        size=sig.recommended_size,
                    )

        # 8. Console summary line
        if self._live_mode:
            mode_note = f" | {placed} live orders"
        elif self._paper_mode:
            mode_note = f" | {placed} placed"
        else:
            mode_note = " | observe only"
        if auto_closed:
            mode_note += f" | {auto_closed} auto-closed"
        news_note  = f" | {n_news_boost} NEWS-BOOSTED" if n_news_boost else ""
        short_note = f" | {n_short_term} SHORT-TERM" if n_short_term else ""
        print(
            f"\n  Cycle {self._cycle:>3} "
            f"| {len(markets):>6,} markets "
            f"| {len(signals):>3} signals "
            f"| {n_high} HIGH"
            f"{news_note}"
            f"{short_note}"
            f" | {n_conflict} CONFLICT"
            f"{mode_note}"
            f"  [{cycle_start.strftime('%H:%M UTC')}]"
        )

        # 9. Show CONFLICT signals prominently; send Telegram alert per CONFLICT/NEWS_BOOST/HIGH
        conflicts = [s for s in signals if s.confidence == Confidence.CONFLICT]
        if conflicts:
            print(f"\n  ◀ {len(conflicts)} CONFLICT signal(s) this cycle:")
            for s in conflicts:
                print(s.pretty())
                await send_signal_alert(s)
        elif signals:
            # Show top 3; send Telegram alert for HIGH signals
            print(f"\n  Top signals:")
            for s in signals[:3]:
                pvt = f" | spot {s.price_vs_target:+.1%} vs target" if s.price_vs_target is not None else ""
                print(
                    f"    [{s.confidence.value:<8}] BUY {s.signal_type.value} "
                    f"@ {s.market_price:.3f}{pvt} — {s.question[:60]}"
                )
                await send_signal_alert(s)  # no-op for MEDIUM/LOW

        # 10. Telegram cycle summary (conflict, news-boost, or every 10th cycle)
        session_pnl = self.trader.session_pnl if hasattr(self.trader, "session_pnl") else 0.0
        await send_cycle_summary(
            cycle=self._cycle,
            market_count=len(markets),
            signal_count=len(signals),
            high_count=n_high,
            conflict_count=n_conflict,
            session_pnl=session_pnl,
            news_boost_count=n_news_boost,
            short_term_count=n_short_term,
        )
        print()

        # 10. Update internal state (HTTP server + SQLite) for API service
        sig_snap    = self._snapshot_signals(signals, markets, ts)
        port_snap   = self._snapshot_portfolio(signals)
        health_snap = self._snapshot_health(signals, ts, len(markets))
        self._internal_state["signals"]   = sig_snap
        self._internal_state["portfolio"] = port_snap
        self._internal_state["health"]    = health_snap
        self._store.set("signals",   sig_snap)
        self._store.set("portfolio", port_snap)
        self._store.set("health",    health_snap)

    # ------------------------------------------------------------------
    # Lightweight position check (runs every POSITION_CHECK_INTERVAL_MINUTES)
    # ------------------------------------------------------------------

    async def _run_position_check(self) -> None:
        """
        Fast inter-cycle check: close resolved/stopped positions and refresh
        the portfolio snapshot. No market scan or signal evaluation.
        """
        if not (self._paper_mode or self._live_mode):
            return
        if not self.trader.positions:
            return
        try:
            closed = await self._close_resolved_positions()
            if closed:
                logger.info(f"[Bot] Position check: {closed} position(s) auto-closed")
        except Exception as exc:
            logger.warning(f"[Bot] Position check failed: {exc}")
            return
        # Refresh portfolio snapshot with cached signal prices
        port_snap = self._snapshot_portfolio()
        self._internal_state["portfolio"] = port_snap
        self._store.set("portfolio", port_snap)

    # ------------------------------------------------------------------
    # Scheduler
    # ------------------------------------------------------------------

    async def run(self) -> None:
        if self._live_mode:
            mode = "LIVE TRADE"
        elif self._paper_mode:
            mode = "PAPER TRADE"
        else:
            mode = "OBSERVE"
        logger.info(
            f"[Bot] Starting in {mode} mode. "
            f"Cycle interval: {self._cycle_interval}m. "
            f"Ctrl+C to stop."
        )
        print(f"\n{'═'*64}")
        print(f"  Polymarket Bot — {mode} mode")
        print(f"  Cycle interval : {self._cycle_interval} minutes")
        print(f"  Signal history : {_signal_history_path()}")
        print(f"{'═'*64}\n")

        try:
            await self._server.start()
        except Exception as exc:
            logger.warning(f"[Bot] Internal server failed to start: {exc} — continuing without it")

        loop             = asyncio.get_running_loop()
        full_interval    = self._cycle_interval * 60
        pos_interval     = self._position_check_interval * 60
        # Trigger full cycle immediately on startup
        last_full_scan   = loop.time() - full_interval
        last_pos_check   = loop.time()

        while not self._stop_event.is_set():
            now = loop.time()
            if now - last_full_scan >= full_interval:
                try:
                    await self._run_cycle()
                except asyncio.CancelledError:
                    break
                except Exception:
                    logger.exception(f"[Bot] Cycle {self._cycle} failed")
                last_full_scan = loop.time()
                last_pos_check = last_full_scan  # full cycle includes position check
            elif now - last_pos_check >= pos_interval:
                try:
                    await self._run_position_check()
                except asyncio.CancelledError:
                    break
                except Exception:
                    logger.exception("[Bot] Position check failed")
                last_pos_check = loop.time()

            # Sleep in 30s ticks so stop signal is always noticed quickly
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=30.0)
            except asyncio.TimeoutError:
                pass  # normal — check timing conditions again

        await self._server.stop()
        await self.scanner.close()
        logger.info(f"[Bot] Stopped after {self._cycle} cycle(s).")
        print(f"\n  Bot stopped after {self._cycle} cycle(s). Signal history saved to {_signal_history_path()}\n")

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
