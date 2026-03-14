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

| # | File | Issue |
|---|------|-------|
| Y1 | `paper_trade.py` | Flat $5 sizing — no Kelly criterion, no confidence-weighted allocation |
| Y2 | `pricer.py` | CoinGecko 429 not handled — price validation silently disabled on rate limit |
| Y3 | `pricer.py` | Yahoo Finance GC=F/SI=F is undocumented; no fallback when it breaks |
| Y4 | `bot.py` | `signal_history.jsonl` grows unbounded — no rotation |
| Y5 | `scanner.py` | `scan_stale()` fetches entire catalogue to filter by date — use API date filter |
| Y6 | `signals.py` | `\bover\b` and `\bdrop\b` in direction regex — some false positives in non-price questions |
| Y7 | `backcheck.py` | `_DATE_RE` uses day=28 as proxy for end-of-month |
| Y8 | `requirements.txt` | Dead deps: `pandas`, `numpy`, `web3`, `py-clob-client` — installed but never imported |
| Y9 | Project | No `.gitignore` entry for `.env` — risk of committing secrets |
| Y10 | `correlator.py` | Imports private names from `signals.py` — breaks silently on refactor |

---

### Still Open — GREEN (can wait)

| # | Issue |
|---|-------|
| G1 | aiohttp session-per-call in `pricer.py` (minor latency) |
| G2 | `scan()` pagination has no hard upper bound |
| G3 | No health check / liveness endpoint |
| G4 | No CONFLICT signal notifications (Slack, email, etc.) |
| G5 | `_classify()` `active=False, closed=False` edge case (minor display) |
| G6 | No live trading implementation (entire real-money path is a stub) |

---

### Health: 🟡 YELLOW

All critical (RED) bugs fixed. Not yet ready for real money due to missing position sizing, no live trading path, and Yahoo Finance fragility. Safe for extended paper trading.

---

## Previous Audits (newest first)

### 2026-03-14 — Initial Comprehensive Audit

**Scope**: Full codebase review of all 9 src/ files pre-production.

**RED issues identified (9)**: observe_only inversion, module constants before load_dotenv, positions never auto-closed, wrong balance restoration, loss limit resetting on restart, duplicate markets from scanner, no API retry, (HIGH)/(LOW) direction not parsed, backcheck silent drop on fetch failure.

**YELLOW issues identified (10)**: flat sizing, rate limit handling, Yahoo Finance fragility, unbounded signal history, inefficient stale scan, regex false positives, date approximation, dead dependencies, missing .gitignore, private name coupling.

**GREEN issues identified (6)**: aiohttp session overhead, unbounded pagination, no health endpoint, no notifications, minor classify edge case, no live trading.

**Health at audit time**: 🔴 RED
