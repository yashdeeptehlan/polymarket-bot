"""
notifier.py

Telegram notifications for signals, trades, and cycle summaries.

Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env to enable.
If either is unset, all functions are silent no-ops (log warning once).

Public API:
    send_signal_alert(signal)
        — CONFLICT signals only (HIGH/MEDIUM/LOW are skipped)

    send_trade_alert(signal, side, price, size)
        — paper or live trade placed

    send_cycle_summary(cycle, market_count, signal_count,
                       high_count, conflict_count, session_pnl)
        — digest sent only when conflict_count > 0 OR cycle % 10 == 0

All functions are async, never raise, and handle missing credentials
gracefully. Uses python-telegram-bot (v20+, async).

Install:
    pip install python-telegram-bot>=20.0
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from src.signals import Signal

_warned_unconfigured = False


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def _bot_token() -> str | None:
    return os.getenv("TELEGRAM_BOT_TOKEN") or None


def _chat_id() -> str | None:
    return os.getenv("TELEGRAM_CHAT_ID") or None


# ---------------------------------------------------------------------------
# Internal send helper
# ---------------------------------------------------------------------------

async def _send(text: str) -> None:
    """
    Send a Telegram message. No-op if credentials aren't configured.
    Parses HTML so callers can use <b>, <i>, <code> tags.
    Logs a warning once if credentials are missing, then stays silent.
    """
    global _warned_unconfigured
    token = _bot_token()
    chat  = _chat_id()
    if not token or not chat:
        if not _warned_unconfigured:
            logger.warning(
                "[notifier] TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set — "
                "notifications disabled. Set both in .env to enable."
            )
            _warned_unconfigured = True
        return
    try:
        from telegram import Bot
        bot = Bot(token=token)
        async with bot:
            await bot.send_message(
                chat_id=chat,
                text=text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
    except ImportError:
        logger.warning(
            "[notifier] python-telegram-bot not installed — "
            "run: pip install python-telegram-bot>=20.0"
        )
    except Exception as exc:
        logger.warning(f"[notifier] Telegram send failed: {exc}")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def send_signal_alert(signal: Signal) -> None:
    """
    Send a Telegram alert for CONFLICT, NEWS_BOOST, and HIGH confidence signals.
    MEDIUM/LOW are intentionally skipped to reduce noise.
    """
    from src.signals import Confidence

    if signal.confidence not in (Confidence.CONFLICT, Confidence.NEWS_BOOST, Confidence.HIGH):
        return

    pvt_line = (
        f"{signal.price_vs_target:+.1%}"
        if signal.price_vs_target is not None
        else "N/A"
    )
    poly_link = f"https://polymarket.com/search?q={_url_encode(signal.question)}"

    if signal.confidence == Confidence.CONFLICT:
        text = (
            f"🚨 <b>CONFLICT SIGNAL DETECTED</b>\n"
            f"{signal.question}\n"
            f"Side: BUY {signal.signal_type.value} @ <code>{signal.market_price:.3f}</code>\n"
            f"Spot vs Target: <b>{pvt_line}</b>\n"
            f"Edge: <code>{signal.edge:+.4f}</code>\n"
            f"🔗 <a href=\"{poly_link}\">{poly_link}</a>"
        )
    elif signal.confidence == Confidence.NEWS_BOOST:
        news_line = (
            f"Recent news: {signal.news_headline} ({signal.news_age_minutes}m ago)\n"
            if signal.news_headline else ""
        )
        text = (
            f"📰 <b>NEWS-BOOSTED SIGNAL</b>\n"
            f"{signal.question}\n"
            f"Side: BUY {signal.signal_type.value} @ <code>{signal.market_price:.3f}</code>\n"
            f"{news_line}"
            f"Edge: <code>{signal.edge:+.4f}</code>\n"
            f"🔗 <a href=\"{poly_link}\">{poly_link}</a>"
        )
    else:  # HIGH
        text = (
            f"📈 <b>HIGH SIGNAL</b>\n"
            f"{signal.question}\n"
            f"Side: BUY {signal.signal_type.value} @ <code>{signal.market_price:.3f}</code>\n"
            f"Spot vs Target: <b>{pvt_line}</b>\n"
            f"Edge: <code>{signal.edge:+.4f}</code>\n"
            f"🔗 <a href=\"{poly_link}\">{poly_link}</a>"
        )

    await _send(text)


async def send_trade_alert(signal: Signal, side: str, price: float, size: float) -> None:
    """Send a Telegram alert when a trade is placed (paper or live)."""
    text = (
        f"📈 <b>PAPER TRADE PLACED</b>\n"
        f"{signal.question}\n"
        f"BUY {side} @ <code>{price:.3f}</code> | Size: <b>${size:.2f}</b>\n"
        f"Confidence: <b>{signal.confidence.value}</b>"
    )

    await _send(text)


async def send_stop_loss_alert(
    question: str, side: str, entry: float, exit_price: float, pnl: float
) -> None:
    """Send a Telegram alert when a stop-loss closes a position."""
    text = (
        f"🛑 <b>STOP LOSS TRIGGERED</b>\n"
        f"{question}\n"
        f"Entry: <code>{entry:.3f}</code> → Exit: <code>{exit_price:.3f}</code>\n"
        f"Loss: <b>${pnl:+.4f}</b> | Side: {side}"
    )
    await _send(text)


async def send_cycle_summary(
    cycle: int,
    market_count: int,
    signal_count: int,
    high_count: int,
    conflict_count: int,
    session_pnl: float,
    news_boost_count: int = 0,
    short_term_count: int = 0,
) -> None:
    """
    Send a cycle digest. Only fires when:
      - conflict_count > 0  (always want to know about conflicts), or
      - news_boost_count > 0 (news-boosted signals are noteworthy), or
      - cycle % 10 == 0     (periodic heartbeat every 10 cycles)
    """
    if conflict_count == 0 and news_boost_count == 0 and cycle % 10 != 0:
        return

    pnl_tag      = "🟢" if session_pnl >= 0 else "🔴"
    news_line    = f" | 📰 NEWS-BOOST: <b>{news_boost_count}</b>" if news_boost_count else ""
    short_line   = f"\n⚡ SHORT-TERM: <b>{short_term_count}</b> signals (resolve in &lt;7 days)" if short_term_count else ""
    text = (
        f"📊 <b>Cycle {cycle}</b> | {market_count:,} markets\n"
        f"Signals: <b>{signal_count}</b> | HIGH: <b>{high_count}</b>"
        f"{news_line} | CONFLICT: <b>{conflict_count}</b>\n"
        f"{pnl_tag} Session P&amp;L: <b>${session_pnl:+.2f}</b>"
        f"{short_line}"
    )

    await _send(text)


# ---------------------------------------------------------------------------
# URL encoding helper (no extra dependency)
# ---------------------------------------------------------------------------

def _url_encode(text: str) -> str:
    from urllib.parse import quote
    return quote(text, safe="")
