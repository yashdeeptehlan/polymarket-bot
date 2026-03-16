"""
api.py

Read-only FastAPI dashboard backend.

Endpoints:
  GET /signals   — last cycle's top signals from logs/signal_history.jsonl
  GET /portfolio — open positions and P&L from logs/paper_trades.jsonl
  GET /health    — bot status, last cycle time, summary metrics

All endpoints are read-only — no state modification.

Run locally (watch only src/ to avoid venv reload storms):
  uvicorn src.api:app --reload --reload-dir src --port 8000

In Docker:
  uvicorn src.api:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# Load .env so PAPER_BALANCE (and any other env) is available when API runs standalone
load_dotenv()

_SIGNAL_HISTORY = Path("logs/signal_history.jsonl")
_TRADE_LOG      = Path("logs/paper_trades.jsonl")
_SESSION_FILE   = Path("logs/session.json")
_STARTING_BALANCE = float(os.getenv("PAPER_BALANCE", "100.0"))

app = FastAPI(title="Polymarket Bot Dashboard", version="1.0.0")

# CORS — allow all origins so the React dev server can call the API directly
# when not using the Vite proxy
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

# All API endpoints live under /api so the React frontend can call them
# via relative /api/* paths whether served from FastAPI or the Vite dev proxy.
router = APIRouter(prefix="/api")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _read_last_jsonl_line(path: Path) -> Optional[dict]:
    """Read the last non-empty line of a JSONL file efficiently."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            pos = max(0, size - 16384)
            f.seek(pos)
            lines = f.read().decode("utf-8", errors="replace").splitlines()
        for line in reversed(lines):
            line = line.strip()
            if line:
                return json.loads(line)
    except (json.JSONDecodeError, OSError):
        return None
    return None


def _load_open_positions() -> list[dict]:
    """Replay paper_trades.jsonl to reconstruct currently open positions."""
    if not _TRADE_LOG.exists():
        return []
    opened: dict[str, dict] = {}
    try:
        with _TRADE_LOG.open() as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                mid = rec.get("market_id")
                ev  = rec.get("event")
                if ev == "open":
                    opened[mid] = rec
                elif ev == "close":
                    opened.pop(mid, None)
    except OSError:
        return []
    return list(opened.values())


def _compute_balance() -> float:
    """Replay the full trade log to compute current balance."""
    if not _TRADE_LOG.exists():
        return _STARTING_BALANCE
    balance = _STARTING_BALANCE
    try:
        with _TRADE_LOG.open() as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                ev = rec.get("event")
                if ev == "open":
                    balance -= rec.get("size_usdc", 0)
                elif ev == "close":
                    balance += rec.get("size_usdc", 0) + rec.get("pnl", 0)
    except OSError:
        pass
    return round(balance, 2)


def _load_session() -> dict:
    """Return today's session P&L dict; zeros if absent or date mismatch."""
    if not _SESSION_FILE.exists():
        return {"session_pnl": 0.0}
    try:
        data = json.loads(_SESSION_FILE.read_text())
        today = datetime.now(timezone.utc).date().isoformat()
        if data.get("date") == today:
            return data
    except (json.JSONDecodeError, OSError):
        pass
    return {"session_pnl": 0.0}


def _get_current_prices_from_signals() -> dict[str, dict]:
    """Get current yes/no prices from the latest signal snapshot, keyed by market_id."""
    last = _read_last_jsonl_line(_SIGNAL_HISTORY)
    if not last:
        return {}
    return {
        s["market_id"]: {"yes_price": s.get("yes_price"), "no_price": s.get("no_price")}
        for s in last.get("signals", [])
        if s.get("market_id")
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/")
def get_root():
    """API root: links to docs and dashboard."""
    return {
        "message": "Polymarket Bot API",
        "docs": "/docs",
        "dashboard": "https://robust-hope-production-9dbe.up.railway.app",
    }


@router.get("/prices")
async def get_prices():
    """Live spot prices + 24h change for the ticker bar (BTC, ETH, SOL, XRP, HYPE, Gold, Silver)."""
    try:
        from src.pricer import get_ticker_prices  # lazy import — avoids startup hang
        return await get_ticker_prices()
    except Exception:
        return {}


@router.get("/health")
def get_health():
    """Bot liveness and summary metrics."""
    last = _read_last_jsonl_line(_SIGNAL_HISTORY)
    session   = _load_session()
    positions = _load_open_positions()

    last_cycle_at     = None
    last_cycle_ago    = None
    cycles_run        = 0
    market_count      = 0
    signal_count      = 0
    conflict_count    = 0
    high_count        = 0

    if last:
        last_cycle_at  = last.get("timestamp")
        cycles_run     = last.get("cycle", 0)
        market_count   = last.get("market_count", 0)
        signal_count   = last.get("signal_count", 0)
        signals        = last.get("signals", [])
        conflict_count = sum(1 for s in signals if s.get("confidence") == "CONFLICT")
        high_count     = sum(1 for s in signals if s.get("confidence") == "HIGH")

        if last_cycle_at:
            try:
                ts = datetime.fromisoformat(last_cycle_at)
                last_cycle_ago = int((datetime.now(timezone.utc) - ts).total_seconds())
            except ValueError:
                pass

    # "running" if last cycle was within 90 minutes (3× default 30m interval)
    if last_cycle_ago is None:
        status = "unknown"
    elif last_cycle_ago < 5400:
        status = "running"
    else:
        status = "stale"

    session_pnl = session.get("session_pnl", 0.0)

    return {
        "status":               status,
        "last_cycle_at":        last_cycle_at,
        "last_cycle_ago_seconds": last_cycle_ago,
        "cycles_run":           cycles_run,
        "market_count":         market_count,
        "signal_count":         signal_count,
        "conflict_count":       conflict_count,
        "high_count":           high_count,
        "open_positions":       len(positions),
        "session_pnl":          session_pnl,
        "halted":               session_pnl <= -10.0,
    }


@router.get("/signals")
def get_signals():
    """Last cycle's top signals, sorted CONFLICT → HIGH → MEDIUM → LOW."""
    last = _read_last_jsonl_line(_SIGNAL_HISTORY)
    if not last:
        return {
            "cycle": 0,
            "timestamp": None,
            "market_count": 0,
            "signal_count": 0,
            "signals": [],
        }
    return {
        "cycle":        last.get("cycle", 0),
        "timestamp":    last.get("timestamp"),
        "market_count": last.get("market_count", 0),
        "signal_count": last.get("signal_count", 0),
        "signals":      last.get("signals", []),
    }


@router.get("/portfolio")
def get_portfolio():
    """Open positions, balance, and session P&L."""
    positions = _load_open_positions()
    balance   = _compute_balance()
    session   = _load_session()
    session_pnl = session.get("session_pnl", 0.0)

    signal_prices = _get_current_prices_from_signals()
    positions_out = []
    for p in positions:
        mid      = p.get("market_id")
        sig_type = p.get("signal_type")
        entry    = p.get("entry_price")
        shares   = p.get("shares")
        sp       = signal_prices.get(mid, {})
        cur      = sp.get("no_price" if sig_type == "NO" else "yes_price")
        upnl     = round((cur - entry) * shares, 4) if (cur is not None and entry and shares) else None
        positions_out.append({
            "market_id":     mid,
            "question":      p.get("question", ""),
            "signal_type":   sig_type,
            "entry_price":   entry,
            "current_price": cur,
            "upnl":          upnl,
            "size_usdc":     p.get("size_usdc"),
            "shares":        shares,
            "opened_at":     p.get("opened_at"),
        })

    return {
        "balance":          balance,
        "starting_balance": _STARTING_BALANCE,
        "open_positions":   len(positions),
        "session_pnl":      session_pnl,
        "halted":           session_pnl <= -10.0,
        "positions":        positions_out,
    }


# ---------------------------------------------------------------------------
# Register router and serve frontend static files
# ---------------------------------------------------------------------------

app.include_router(router)

# Serve the built React frontend from frontend/dist/ when it exists.
# This lets the FastAPI process serve both the API (/api/*) and the dashboard (/).
# Skipped in dev/test environments where the dist hasn't been built yet.
_DIST = Path("frontend/dist")
if _DIST.exists():
    app.mount("/", StaticFiles(directory=str(_DIST), html=True), name="static")


# ---------------------------------------------------------------------------
# Entry point — used when running `python -m src.api` directly (e.g. Railway)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("src.api:app", host="0.0.0.0", port=port)
