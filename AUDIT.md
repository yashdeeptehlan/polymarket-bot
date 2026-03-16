# Polymarket Bot — Audit Log

---

## Latest Audit: 2026-03-14 (updated with test coverage)

### Fixed This Session

All 9 RED critical bugs resolved:

| # | File | Fix |
|---|------|-----|
| 1 | `bot.py` | **`observe_only` inversion**: renamed to `_paper_mode`, `PAPER_TRADE=true` now correctly enables paper trading; `false` → observe only |
| 2 | `bot.py`, `scanner.py`, `signals.py` | **Module-level env constants**: moved `CYCLE_INTERVAL_MINUTES`, `SCANNER_MIN_DAYS_OUT`, `SIGNAL_MIN_DAYS/MAX_DAYS/LIQUIDITY/TOP_N/POOL_SIZE/SIZE` into `__init__()` — `.env` overrides now apply correctly |
| 3 | `bot.py` | **Positions never closed**: added `_close_resolved_positions()` called each cycle — YES closes at ≥0.95, NO closes when yes_price ≤0.05; calls `paper_trader.close_position()` |
| 4 | `paper_trade.py` | **Balance restoration wrong**: `_load_positions()` now replays full JSONL history (opens subtract, closes add back stake+pnl) — correct balance across restarts |
| 5 | `paper_trade.py` | **Loss limit reset on restart**: added `logs/session.json` persistence keyed by UTC date — `session_pnl` restored if same day, written after every close |
| 6 | `scanner.py` | **Duplicate markets**: added `_dedup()` static method, applied after both `scan()` and `scan_stale()` — logs count removed |
| 7 | `scanner.py` | **No retry on API errors**: added `_fetch_page_retrying()` with `@retry(stop_after_attempt(3), wait_exponential(min=1, max=10))`; `_paginate()` catches `RetryError`, skips page, stops after 3 consecutive failures |
| 8 | `signals.py` | **`(HIGH)`/`(LOW)` direction not parsed**: added `\(HIGH\)` to `_UPWARD_RE`, `\(LOW\)` to `_DOWNWARD_RE`; fixed false gold asset matches — "Gold Card/Cards" and "gold medal" now excluded via negative lookahead |
| 9 | `backcheck.py` | **Market state**: `market_closed` now includes `active=False`; failed fetches produce an ERROR placeholder row instead of silent drop |

Also fixed in bot.py: replaced deprecated `asyncio.get_event_loop()` with `asyncio.get_running_loop()`.

**Dashboard and Docker (post–TASK 2/3):** FastAPI at `src/api.py` (GET /signals, /portfolio, /health), React frontend in `frontend/`, and Docker (root Dockerfile, frontend/Dockerfile, docker-compose.yml) were added. Fixed API env handling: `api.py` now calls `load_dotenv()` at import so `PAPER_BALANCE` is read from `.env` when the API runs standalone (uvicorn).

**YELLOW fixes (2026-03-14):** Y4 — signal_history rotation. Y8 — dead deps removed. Y2 — CoinGecko 429. Y3 — Yahoo + DISABLE_YAHOO_COMMODITIES. Y5 — scan_stale API date filter. Y6 — direction regex. Y7 — resolver monthrange. Y10 — correlator public API. **Y1 — Position sizing:** `signals.py` supports `SIGNAL_SIZING=confidence` with `SIGNAL_SIZE_HIGH` (default 5), `SIGNAL_SIZE_MEDIUM` (3), `SIGNAL_SIZE_LOW` (2); CONFLICT = 0. Paper trader rejects zero-size trades.

### Test Coverage Added (2026-03-14)

74 pytest unit tests across 2 files, zero network calls (all mocked):

| File | Count | Bugs covered |
|------|-------|--------------|
| `tests/test_signals.py` | 53 | #1 PAPER_TRADE flag, #3 (HIGH)/(LOW) parsing, #4 gold false-positives, #7 sports filter, #8 EV filter, #9 sort order |
| `tests/test_scanner.py` | 21 | #2 deduplication, #5 balance restoration, #6 session P&L persistence |

All 74 pass: `pytest tests/ -v`

---

### Still Open — RED (must fix before real money)

None remaining from the original 9.

---

### Still Open — YELLOW (fix before public launch)

None. All YELLOW items addressed.

*Fixed: Y1 (confidence-weighted sizing via SIGNAL_SIZING + SIGNAL_SIZE_HIGH/MEDIUM/LOW), Y2–Y10 as previously noted.*

---

### Still Open — GREEN (can wait)

| # | Issue |
|---|-------|
| G1 | aiohttp session-per-call in `pricer.py` (minor latency) |
| G2 | `scan()` pagination has no hard upper bound |
| G3 | ~~No health check / liveness endpoint~~ — GET /health added in dashboard API |
| G4 | No CONFLICT signal notifications (Slack, email, etc.) |
| G5 | `_classify()` `active=False, closed=False` edge case (minor display) |
| G6 | No live trading implementation (entire real-money path is a stub) |

---

### Dashboard Visual Redesign (2026-03-14)

**Priority 1 — Live asset ticker bar:**
- Added `GET /prices` endpoint to `api.py` (lazy-imports `pricer.get_ticker_prices()`)
- Added `get_ticker_prices()` to `pricer.py` — single CoinGecko request with `include_24hr_change=true` for BTC/ETH/SOL/XRP/HYPE; Yahoo Finance with `previousClose` for Gold/Silver
- New `TickerBar.jsx` component: sticky below header, 30s refresh, price + 24h % change colored green/red, each asset links to TradingView chart

**Priority 2 — Trading terminal visual refresh:**
- Darker base (`#0a0e1a`/`#0d1117`/`#080c14`), tighter spacing, GitHub-dark palette
- Glowing pulsing status dot (`status-dot-running` animation) when bot is running
- CONFLICT badge: animated red glow pulse (`conflict-pulse` keyframes)
- HIGH/MEDIUM badges: subtle `box-shadow` glow
- Signals table: vertical grid lines on `td`/`th` for terminal feel
- Portfolio stat cards: `stat-value-row` with deterministic SVG sparkline (visual only, not real data)

**Priority 3 — Position P&L:**
- `GET /portfolio` now enriches each position with `current_price` (from latest signal snapshot) and `upnl` = `(current_price − entry_price) × shares`
- Portfolio table: new Current and P&L columns, P&L colored green/red
- `_get_current_prices_from_signals()` helper in `api.py` (file-only, no network)

All 74 tests still pass.

### API standalone scan mode (2026-03-16)

**Problem:** Bot and API run as separate Railway services with separate filesystems. API always saw empty log files.

**Fix:** `api.py` now runs its own MarketScanner → SignalEngine scan cycle and caches results in memory (TTL 30 minutes). On startup, a background scan fires via FastAPI lifespan. GET /signals returns `{"status": "scanning"}` if no cache exists yet, falls back to `signal_history.jsonl` if present (local dev), and triggers a background refresh when stale. GET /health now includes `cache_age_seconds` and `data_source: "cache" | "file" | "empty"`. Scanner and SignalEngine are lazy-imported to avoid startup hang.

All 74 tests still pass.

### Health: 🟢 GREEN (paper trading)

All RED and YELLOW items addressed. Confidence-weighted position sizing available via `SIGNAL_SIZING=confidence`. Dashboard is a full trading terminal UI with live ticker, P&L columns, and visual confidence indicators. API now self-sufficient on Railway (no shared filesystem needed). Not for real money (no live trading implementation); safe for extended paper trading and dashboard use.

---

## Previous Audits (newest first)

### 2026-03-14 — Initial Comprehensive Audit

**Scope**: Full codebase review of all 9 src/ files pre-production.

**RED issues identified (9)**: observe_only inversion, module constants before load_dotenv, positions never auto-closed, wrong balance restoration, loss limit resetting on restart, duplicate markets from scanner, no API retry, (HIGH)/(LOW) direction not parsed, backcheck silent drop on fetch failure.

**YELLOW issues identified (10)**: flat sizing, rate limit handling, Yahoo Finance fragility, unbounded signal history, inefficient stale scan, regex false positives, date approximation, dead dependencies, missing .gitignore, private name coupling.

**GREEN issues identified (6)**: aiohttp session overhead, unbounded pagination, no health endpoint, no notifications, minor classify edge case, no live trading.

**Health at audit time**: 🔴 RED
