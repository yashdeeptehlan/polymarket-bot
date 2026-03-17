"""
api.py

Read-only FastAPI dashboard backend.

Endpoints:
  GET /signals   — last cycle's top signals (from cache or live scan)
  GET /portfolio — open positions and P&L from logs/paper_trades.jsonl
  GET /health    — bot status, last cycle time, summary metrics
  GET /prices    — live spot prices + 24h change for the ticker bar

When running on Railway (no shared filesystem with the bot service), the API
runs its own in-memory scan cycle. Cache TTL is 30 minutes. On startup a
background scan fires immediately. If a request arrives before the first scan
completes, /signals returns {"status": "scanning"} and /health reflects the
empty-cache state.

All endpoints are read-only — no state modification.

Run locally (watch only src/ to avoid venv reload storms):
  uvicorn src.api:app --reload --reload-dir src --port 8000

In Docker:
  uvicorn src.api:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import aiohttp
from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# Load .env so PAPER_BALANCE (and any other env) is available when API runs standalone
load_dotenv()

# Import after load_dotenv so get_data_dir() can read env if needed in future
from src.paths import get_data_dir  # noqa: E402

# Railway private networking: bot exposes an internal HTTP server on port 8001.
# Set BOT_INTERNAL_URL=http://<service>.railway.internal:8001 to enable.
# When set, /api/signals, /api/portfolio, /api/health proxy from the bot first.
# Falls back to own scan / file replay when unset or unreachable.
BOT_INTERNAL_URL = os.getenv("BOT_INTERNAL_URL", "").rstrip("/")

_data_dir         = get_data_dir()
_SIGNAL_HISTORY   = _data_dir / "signal_history.jsonl"
_TRADE_LOG        = _data_dir / "paper_trades.jsonl"
_SESSION_FILE     = _data_dir / "session.json"
_STARTING_BALANCE = float(os.getenv("PAPER_BALANCE", "100.0"))

print(
    f"[API] Data directory: {_data_dir} | "
    f"BOT_INTERNAL_URL: {BOT_INTERNAL_URL or '(not set — standalone mode)'}",
    flush=True,
)

_CACHE_TTL_SECONDS  = 1800  # 30 minutes
_PRICES_CACHE_TTL   = 60   # seconds — return cached prices if fresher than this


# ---------------------------------------------------------------------------
# In-memory scan cache
# ---------------------------------------------------------------------------

_cache: dict = {
    "signals":   None,   # list[dict] — serialized signals from last scan
    "last_scan": None,   # datetime (UTC) of last successful scan
    "scanning":  False,  # True while a background scan is in-flight
    "cycle":     0,
    "market_count": 0,
    "signal_count": 0,
    "timestamp": None,
}

# Prices cache — avoids a fresh network fetch on every ticker bar refresh
_prices_cache:    dict             = {}
_prices_cache_at: Optional[datetime] = None

_scan_lock = asyncio.Lock()


def _cache_age_seconds() -> Optional[int]:
    """Seconds since last successful scan, or None if never scanned."""
    if _cache["last_scan"] is None:
        return None
    return int((datetime.now(timezone.utc) - _cache["last_scan"]).total_seconds())


def _cache_is_fresh() -> bool:
    age = _cache_age_seconds()
    return age is not None and age < _CACHE_TTL_SECONDS


async def _run_scan() -> None:
    """
    Run one MarketScanner → SignalEngine cycle and populate _cache.
    Skipped if a scan is already in progress.
    """
    async with _scan_lock:
        if _cache["scanning"]:
            return
        _cache["scanning"] = True

    try:
        # Lazy imports — top-level imports of scanner/signals cause startup hangs
        # on some environments (aiohttp + FastAPI event-loop interaction).
        from src.scanner import MarketScanner
        from src.signals import SignalEngine

        scanner = MarketScanner()
        engine  = SignalEngine()

        markets = await scanner.scan()
        signals = await engine.evaluate_all(markets)

        now = datetime.now(timezone.utc).isoformat()
        serialized = [
            {
                "market_id":        s.market_id,
                "question":         s.question,
                "signal_type":      s.signal_type.value,
                "yes_price":        s.yes_price,
                "no_price":         s.no_price,
                "market_price":     s.market_price,
                "edge":             s.edge,
                "recommended_size": s.recommended_size,
                "reason":           s.reason,
                "confidence":       s.confidence.value,
                "confidence_reason": s.confidence_reason,
                "price_vs_target":  s.price_vs_target,
                "end_date":          s.end_date,
                "end_date_days":     s.end_date_days,
                "category":          s.category,
                "news_headline":     s.news_headline,
                "news_age_minutes":  s.news_age_minutes,
            }
            for s in signals
        ]

        _cache["signals"]      = serialized
        _cache["last_scan"]    = datetime.now(timezone.utc)
        _cache["cycle"]        = (_cache["cycle"] or 0) + 1
        _cache["market_count"] = len(markets)
        _cache["signal_count"] = len(serialized)
        _cache["timestamp"]    = now

    except Exception as exc:
        # Log but don't crash — stale cache stays usable
        from loguru import logger
        logger.warning(f"[API] Background scan failed: {exc}")
    finally:
        async with _scan_lock:
            _cache["scanning"] = False


def _trigger_background_scan() -> None:
    """Fire-and-forget background scan (safe to call from sync or async context)."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            asyncio.create_task(_run_scan())
    except RuntimeError:
        pass


# ---------------------------------------------------------------------------
# FastAPI lifespan — kick off first scan on startup
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    asyncio.create_task(_run_scan())
    yield


app = FastAPI(title="Polymarket Bot Dashboard", version="1.0.0", lifespan=lifespan)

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
# Internal helpers (file-based, used when log files exist locally)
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


def _load_closed_trades() -> list[dict]:
    """Read all event=close records from paper_trades.jsonl."""
    if not _TRADE_LOG.exists():
        return []
    closed = []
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
                if rec.get("event") == "close":
                    rec.setdefault("reason", "RESOLVED")   # backward-compat
                    rec.setdefault("category", "")         # backward-compat
                    closed.append(rec)
    except OSError:
        return []
    return closed


def _get_current_prices_from_cache() -> dict[str, dict]:
    """Get current yes/no prices from the in-memory cache, keyed by market_id."""
    signals = _cache.get("signals") or []
    return {
        s["market_id"]: {"yes_price": s.get("yes_price"), "no_price": s.get("no_price")}
        for s in signals
        if s.get("market_id")
    }


def _get_current_prices_from_signals() -> dict[str, dict]:
    """
    Get current yes/no prices keyed by market_id.
    Prefers in-memory cache; falls back to signal_history.jsonl if present.
    """
    if _cache.get("signals"):
        return _get_current_prices_from_cache()
    last = _read_last_jsonl_line(_SIGNAL_HISTORY)
    if not last:
        return {}
    return {
        s["market_id"]: {"yes_price": s.get("yes_price"), "no_price": s.get("no_price")}
        for s in last.get("signals", [])
        if s.get("market_id")
    }


# ---------------------------------------------------------------------------
# Bot internal networking helper
# ---------------------------------------------------------------------------

async def _fetch_bot_internal(path: str) -> Optional[dict]:
    """
    Fetch JSON from the bot's internal HTTP server.
    Returns the parsed dict on success, None on any error (timeout, connection
    refused, non-200 status, etc.).  Timeout is 5 seconds — fast enough to
    not block the API response when the bot is unreachable.
    """
    if not BOT_INTERNAL_URL:
        return None
    url = f"{BOT_INTERNAL_URL}{path}"
    try:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    return await resp.json(content_type=None)
    except Exception:
        pass
    return None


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
    global _prices_cache, _prices_cache_at
    now = datetime.now(timezone.utc)
    # Return cached data if it's fresh enough — makes subsequent page loads instant
    if _prices_cache and _prices_cache_at is not None:
        age = (now - _prices_cache_at).total_seconds()
        if age < _PRICES_CACHE_TTL:
            return _prices_cache
    try:
        from src.pricer import get_ticker_prices  # lazy import — avoids startup hang
        data = await get_ticker_prices()
        # Only cache if CoinGecko returned at least one real crypto price.
        # A 429 or timeout causes all crypto prices to be None — in that case
        # keep the stale cache rather than replacing it with empty data.
        crypto_ok = any(
            data.get(k, {}).get("price") is not None
            for k in ("bitcoin", "ethereum", "solana")
        )
        if crypto_ok:
            _prices_cache    = data
            _prices_cache_at = now
        elif _prices_cache:
            # CoinGecko failed; merge fresh commodity prices into the stale cache
            merged = dict(_prices_cache)
            for k in ("gold", "silver"):
                if data.get(k, {}).get("price") is not None:
                    merged[k] = data[k]
            return merged
        return data
    except Exception:
        return _prices_cache if _prices_cache else {}  # stale on error, never empty


@router.get("/health")
async def get_health():
    """Bot liveness and summary metrics."""
    # Prefer bot's live state when private networking is configured
    bot_data = await _fetch_bot_internal("/internal/health")
    if bot_data and bot_data.get("status") is not None:
        # Normalize field names — bot snapshot uses "cycle" but frontend expects "cycles_run";
        # also compute last_cycle_ago_seconds at request time (baked value would be stale).
        cycles_run = bot_data.get("cycles_run") or bot_data.get("cycle", 0)
        last_cycle_at  = bot_data.get("last_cycle_at")
        last_cycle_ago: Optional[int] = None
        if last_cycle_at:
            try:
                ts = datetime.fromisoformat(last_cycle_at)
                last_cycle_ago = int((datetime.now(timezone.utc) - ts).total_seconds())
            except ValueError:
                pass
        return {
            **bot_data,
            "cycles_run":             cycles_run,
            "last_cycle_ago_seconds": last_cycle_ago,
            "cache_age_seconds":      _cache_age_seconds(),
            "data_source":            "bot_internal",
            "halted":                 bot_data.get("halted", False),
        }

    positions = _load_open_positions()
    session   = _load_session()

    # Prefer in-memory cache; fall back to signal_history.jsonl
    if _cache.get("signals") is not None:
        signals        = _cache["signals"]
        last_cycle_at  = _cache.get("timestamp")
        cycles_run     = _cache.get("cycle", 0)
        market_count   = _cache.get("market_count", 0)
        signal_count   = _cache.get("signal_count", 0)
        data_source    = "cache"
    else:
        last = _read_last_jsonl_line(_SIGNAL_HISTORY)
        if last:
            signals       = last.get("signals", [])
            last_cycle_at = last.get("timestamp")
            cycles_run    = last.get("cycle", 0)
            market_count  = last.get("market_count", 0)
            signal_count  = last.get("signal_count", 0)
            data_source   = "file"
        else:
            signals       = []
            last_cycle_at = None
            cycles_run    = 0
            market_count  = 0
            signal_count  = 0
            data_source   = "empty"

    conflict_count = sum(1 for s in signals if s.get("confidence") == "CONFLICT")
    high_count     = sum(1 for s in signals if s.get("confidence") == "HIGH")

    last_cycle_ago = None
    if last_cycle_at:
        try:
            ts = datetime.fromisoformat(last_cycle_at)
            last_cycle_ago = int((datetime.now(timezone.utc) - ts).total_seconds())
        except ValueError:
            pass

    # "running" if last cycle was within 90 minutes (3× default 30m interval)
    if last_cycle_ago is None:
        status = "scanning" if _cache["scanning"] else "unknown"
    elif last_cycle_ago < 5400:
        status = "running"
    else:
        status = "stale"

    session_pnl = session.get("session_pnl", 0.0)
    cache_age   = _cache_age_seconds()

    return {
        "status":                 status,
        "last_cycle_at":          last_cycle_at,
        "last_cycle_ago_seconds": last_cycle_ago,
        "cycles_run":             cycles_run,
        "market_count":           market_count,
        "signal_count":           signal_count,
        "conflict_count":         conflict_count,
        "high_count":             high_count,
        "open_positions":         len(positions),
        "session_pnl":            session_pnl,
        "halted":                 session_pnl <= -10.0,
        "cache_age_seconds":      cache_age,
        "data_source":            data_source,
        "averaging_down_enabled": os.getenv("AVERAGING_DOWN", "false").lower() == "true",
    }


@router.get("/signals")
async def get_signals():
    """Last cycle's top signals, sorted CONFLICT → HIGH → MEDIUM → LOW."""
    # Prefer bot's live internal state when private networking is configured
    bot_data = await _fetch_bot_internal("/internal/signals")
    if bot_data and bot_data.get("signals") is not None:
        return {**bot_data, "data_source": "bot_internal"}

    # If cache is fresh, return it immediately
    if _cache_is_fresh() and _cache.get("signals") is not None:
        return {
            "cycle":        _cache["cycle"],
            "timestamp":    _cache["timestamp"],
            "market_count": _cache["market_count"],
            "signal_count": _cache["signal_count"],
            "signals":      _cache["signals"],
            "data_source":  "cache",
        }

    # Fall back to log file if present
    last = _read_last_jsonl_line(_SIGNAL_HISTORY)
    if last:
        # Trigger a background refresh if cache is stale (but file data is usable now)
        if not _cache["scanning"]:
            _trigger_background_scan()
        return {
            "cycle":        last.get("cycle", 0),
            "timestamp":    last.get("timestamp"),
            "market_count": last.get("market_count", 0),
            "signal_count": last.get("signal_count", 0),
            "signals":      last.get("signals", []),
            "data_source":  "file",
        }

    # No data anywhere — trigger a scan if not already running
    if not _cache["scanning"]:
        _trigger_background_scan()

    return {
        "cycle":        0,
        "timestamp":    None,
        "market_count": 0,
        "signal_count": 0,
        "signals":      [],
        "status":       "scanning",
        "data_source":  "empty",
    }


@router.get("/portfolio")
async def get_portfolio():
    """Open positions, balance, and session P&L."""
    # Prefer bot's live state (already includes current_price + upnl)
    bot_data = await _fetch_bot_internal("/internal/portfolio")
    if bot_data and bot_data.get("positions") is not None:
        return {**bot_data, "data_source": "bot_internal"}

    positions   = _load_open_positions()
    balance     = _compute_balance()
    session     = _load_session()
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
            "end_date":      p.get("end_date", ""),
            "category":      p.get("category", ""),
        })

    return {
        "balance":          balance,
        "starting_balance": _STARTING_BALANCE,
        "open_positions":   len(positions),
        "session_pnl":      session_pnl,
        "halted":           session_pnl <= -10.0,
        "positions":        positions_out,
        "closed_positions": _load_closed_trades(),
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
