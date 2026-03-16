"""
notifier.py

Optional Slack webhook notifications for CONFLICT signals.

Set SLACK_WEBHOOK_URL in .env to enable. If unset, all functions are no-ops.

Usage (called by bot.py each cycle):
    from src.notifier import notify_conflicts
    await notify_conflicts(conflict_signals, cycle=3)

Message format: one Slack message per cycle listing all CONFLICT signals,
with question text, BUY direction, market price, and spot vs target %.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import aiohttp
from loguru import logger

if TYPE_CHECKING:
    from src.signals import Signal

_TIMEOUT = aiohttp.ClientTimeout(total=10)


def _webhook_url() -> str | None:
    return os.getenv("SLACK_WEBHOOK_URL") or None


def _build_payload(signals: list[Signal], cycle: int) -> dict:
    """Build a Slack incoming-webhook JSON payload."""
    lines = [f"*⚡ {len(signals)} CONFLICT signal(s) — Cycle {cycle}*"]
    lines.append(
        "_These markets may be mispriced: signal direction contradicts live spot price._"
    )
    lines.append("")
    for s in signals:
        pvt = (
            f"  spot {s.price_vs_target:+.1%} vs target"
            if s.price_vs_target is not None
            else ""
        )
        lines.append(
            f"• *BUY {s.signal_type.value}* @ {s.market_price:.3f}{pvt}\n"
            f"  _{s.question[:120]}_"
        )
        if s.confidence_reason:
            lines.append(f"  {s.confidence_reason}")
    return {"text": "\n".join(lines)}


async def notify_conflicts(signals: list[Signal], cycle: int) -> None:
    """
    Post a Slack message listing all CONFLICT signals for this cycle.
    No-op if SLACK_WEBHOOK_URL is not set or signals list is empty.
    Logs a warning on HTTP errors but never raises.
    """
    if not signals:
        return
    url = _webhook_url()
    if not url:
        return

    payload = _build_payload(signals, cycle)
    try:
        async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
            async with session.post(url, json=payload) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    logger.warning(
                        f"[notifier] Slack webhook returned {resp.status}: {text[:200]}"
                    )
                else:
                    logger.debug(
                        f"[notifier] Sent Slack notification: {len(signals)} CONFLICT signal(s)"
                    )
    except Exception as exc:
        logger.warning(f"[notifier] Slack notification failed: {exc}")
