"""
notifier.py

Telegram notifications for signals, trades, and cycle summaries.

Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env to enable.
If either is unset, all functions are silent no-ops (log only).

Public API:
    send_signal_alert(signal)
        — CONFLICT or HIGH signal found this cycle

    send_cycle_summary(cycle, market_count, signal_count, high_count,
                       conflict_count, session_pnl)
        — end-of-cycle digest

    send_trade_alert(signal, size_usdc, shares)
        — paper or live trade placed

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


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def _bot_token() -> str | None:
    return os.getenv("TELEGRAM_BOT_TOKEN") or None


def _chat_id() -> str | None:
    return os.getenv("TELEGRAM_CHAT_ID") or None


def _configured() -> bool:
    return bool(_bot_token() and _chat_id())


# ---------------------------------------------------------------------------
# Internal send helper
# ---------------------------------------------------------------------------

async def _send(text: str) -> None:
    """
    Send a Telegram message. No-op if credentials aren't configured.
    Parses HTML so callers can use <b>, <i>, <code> tags.
    """
    token = _bot_token()
    chat  = _chat_id()
    if not token or not chat:
        return
    try:
        from telegram import Bot
        from telegram.error import TelegramError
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
    Send a Telegram alert for a CONFLICT or HIGH confidence signal.
    Skipped for MEDIUM / LOW to avoid noise.
    """
    from src.signals import Confidence

    if signal.confidence not in (Confidence.CONFLICT, Confidence.HIGH):
        return

    if signal.confidence == Confidence.CONFLICT:
        header = "⚡ <b>CONFLICT SIGNAL</b>"
    else:
        header = "🎯 <b>HIGH SIGNAL</b>"

    pvt_line = ""
    if signal.price_vs_target is not None:
        pvt_line = f"\nSpot vs Target: <b>{signal.price_vs_target:+.1%}</b>"

    reason_line = ""
    if signal.confidence_reason:
        reason_line = f"\n<i>{signal.confidence_reason}</i>"

    poly_link = (
        f"https://polymarket.com/search?q={_url_encode(signal.question)}"
    )

    text = (
        f"{header}\n"
        f"Market: {signal.question[:120]}\n"
        f"Side: BUY {signal.signal_type.value} @ <code>{signal.market_price:.3f}</code>"
        f"{pvt_line}\n"
        f"Edge: <code>{signal.edge:+.4f}</code>"
        f"{reason_line}\n"
        f"→ <a href=\"{poly_link}\">Polymarket</a>"
    )

    await _send(text)


async def send_cycle_summary(
    cycle: int,
    market_count: int,
    signal_count: int,
    high_count: int,
    conflict_count: int,
    session_pnl: float,
) -> None:
    """Send a brief end-of-cycle digest."""
    pnl_str = f"{session_pnl:+.2f}"
    pnl_tag = "🟢" if session_pnl >= 0 else "🔴"

    text = (
        f"📊 <b>Cycle {cycle} Complete</b>\n"
        f"Markets: <b>{market_count:,}</b> | Signals: <b>{signal_count}</b>\n"
        f"HIGH: <b>{high_count}</b> | CONFLICT: <b>{conflict_count}</b>\n"
        f"{pnl_tag} Session P&amp;L: <b>${pnl_str}</b>"
    )

    await _send(text)


async def send_trade_alert(signal: Signal, size_usdc: float, shares: float) -> None:
    """Send a Telegram alert when a trade is placed (paper or live)."""
    poly_link = (
        f"https://polymarket.com/search?q={_url_encode(signal.question)}"
    )

    text = (
        f"📈 <b>PAPER TRADE PLACED</b>\n"
        f"BUY {signal.signal_type.value} @ <code>{signal.market_price:.3f}</code>\n"
        f"Market: {signal.question[:100]}\n"
        f"Size: <b>${size_usdc:.2f}</b> | Shares: <code>{shares:.4f}</code>\n"
        f"Confidence: <b>{signal.confidence.value}</b>\n"
        f"→ <a href=\"{poly_link}\">Polymarket</a>"
    )

    await _send(text)


# ---------------------------------------------------------------------------
# URL encoding helper (no extra dependency)
# ---------------------------------------------------------------------------

def _url_encode(text: str) -> str:
    from urllib.parse import quote
    return quote(text, safe="")
