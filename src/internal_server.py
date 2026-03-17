"""
internal_server.py

Lightweight aiohttp HTTP server that exposes live bot state to the API
service via Railway private networking.

Endpoints (default port 8001, override with INTERNAL_PORT env var):
  GET /internal/signals   — latest signal cycle data
  GET /internal/portfolio — current open positions and P&L
  GET /internal/health    — bot status and cycle metrics

The server is started by bot.py alongside the main trading loop in the same
asyncio event loop. State is provided via a shared dict that the bot updates
after each cycle — no locking needed (single-threaded asyncio event loop).

This server is NOT authenticated. It is only reachable via Railway's private
network (*.railway.internal hostnames), not from the public internet.

To reach it from the API service set:
  BOT_INTERNAL_URL=http://<service-name>.railway.internal:8001
"""

from __future__ import annotations

import json
import os

from aiohttp import web
from loguru import logger

_PORT = int(os.getenv("INTERNAL_PORT", "8001"))

_FALLBACKS: dict[str, dict] = {
    "signals":   {"cycle": 0, "signals": [], "signal_count": 0, "market_count": 0},
    "portfolio": {"balance": 0.0, "positions": [], "closed_positions": [], "open_positions": 0, "session_pnl": 0.0},
    "health":    {"status": "starting"},
}


class InternalServer:
    """
    aiohttp web server serving the bot's in-memory state as JSON.

    Args:
        state: Shared dict. Bot writes "signals", "portfolio", "health" keys
               after each cycle. Server reads from it on every request.
    """

    def __init__(self, state: dict) -> None:
        self._state  = state
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/internal/signals",   self._handle_signals)
        app.router.add_get("/internal/portfolio", self._handle_portfolio)
        app.router.add_get("/internal/health",    self._handle_health)

        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", _PORT)
        await site.start()
        logger.info(f"[InternalServer] Listening on 0.0.0.0:{_PORT}")

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    def _respond(self, key: str) -> web.Response:
        data = self._state.get(key) or _FALLBACKS[key]
        return web.Response(text=json.dumps(data), content_type="application/json")

    async def _handle_signals(self,   _: web.Request) -> web.Response:
        return self._respond("signals")

    async def _handle_portfolio(self, _: web.Request) -> web.Response:
        return self._respond("portfolio")

    async def _handle_health(self,    _: web.Request) -> web.Response:
        return self._respond("health")
