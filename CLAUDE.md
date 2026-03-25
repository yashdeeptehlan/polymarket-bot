# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

**Handoff (2026-03-25):** All RED/YELLOW/G1/G2/G4/G5 done; G6 structure in place; 91 tests passing. Health: GREEN. News integration: `NEWS_BOOST` tier. SHORT_TERM labeling with `⚡ SHORT` badge. Scanner keepalive: 200ms inter-page delay + heartbeat every 25 pages + `Connection: keep-alive` header. CoinGecko 429: wait 60s + retry once + stale cache fallback. Trade history: `_load_positions()` now rebuilds `closed_trades` from JSONL; bot startup snapshots portfolio before first request. Trade loop: re-entry guard removed; only duplicate guard + daily-loss halt remain. Entry ceiling: `MAX_ENTRY_YES=0.90` blocks YES >0.90 and NO where yes_price <0.10. `STOP_LOSS_THRESHOLD=0.05`. **Oracle Cloud migration:** `Dockerfile` + `docker-compose.yml` (bot/api/frontend/caddy) + `Caddyfile`; shared `app_data` volume at `/data`; no `BOT_INTERNAL_URL` needed. Polymarket now ~385 pages / 38k markets. See `AUDIT.md`.

## Commands

```bash
# Activate the venv first — always required
source venv/bin/activate

# Run the bot (paper trade mode by default)
python -m src.bot

# One-shot diagnostic tools
python -m src.backcheck          # Portfolio P&L review
python -m src.correlator         # Find monotonicity violations across related markets
python -m src.resolver           # Find stale/unresolved markets (--days N)

# Syntax-check all source files
python -m py_compile src/*.py

# Quick smoke test (no network)
python -c "from src.signals import SignalEngine; from src.scanner import MarketScanner; print('OK')"

# Run the full test suite (no network calls — all mocked)
python -m pytest tests/ -v

# Run a single test file
python -m pytest tests/test_signals.py -v
python -m pytest tests/test_scanner.py -v

# Dashboard (read-only): API + React frontend
python -m uvicorn src.api:app --reload --reload-dir src --port 8000   # from repo root; --reload-dir src avoids venv reload storms
cd frontend && npm install && npm run dev   # frontend at http://localhost:3000, proxies /api to :8000
cd frontend && npm run build               # rebuild production bundle → frontend/dist/ (commit after every frontend change)
```

Note: pytest runs take ~2–3 minutes due to import overhead from the large venv (aiohttp, tenacity, etc.). All tests are unit tests — no network calls.

## Architecture

The bot is a single async pipeline that runs on a configurable interval:

Two-speed loop (see `run()` in bot.py):
- **Full cycle** (every `CYCLE_INTERVAL_MINUTES=30`): scan + signals + execute
- **Position check** (every `POSITION_CHECK_INTERVAL_MINUTES=5`): close resolved + refresh portfolio snapshot only

Full cycle pipeline:
```
_close_resolved_positions()   ← auto-closes positions at threshold prices + stop-loss
    ↓
MarketScanner.scan()          ← paginates Gamma API, deduplicates, filters
    ↓
NewsFetcher.get_recent_news() ← fetches 5 RSS feeds (cached 5 min); returns items ≤30 min old
    ↓
SignalEngine.evaluate_all()   ← filters, enriches with spot prices, ranks, detects category;
                                  applies NEWS_BOOST for signals with matching news < 15 min old
    ↓
PaperTrader.execute()         ← paper trades HIGH + NEWS_BOOST; re-entry guard (>0.03 price move);
                                  averaging-down path if AVERAGING_DOWN=true
```

**Critical constraint:** All `os.getenv()` calls that should be configurable via `.env` must live inside `__init__()` methods, not at module level. `load_dotenv()` runs in `bot.main()` — any module-level `os.getenv()` call executes before `.env` is loaded and silently ignores overrides. Exception: `src/api.py` calls `load_dotenv()` at import so the API can run standalone (uvicorn) and still read `.env` for `PAPER_BALANCE`.

### Dashboard (API + frontend)

The dashboard is read-only: `src/api.py` (FastAPI) and the React app in `frontend/` read signals from an in-memory cache or log files, and portfolio/session data from `paper_trades.jsonl` / `session.json`. They do not start or stop the bot.

Endpoints: `GET /signals`, `GET /portfolio`, `GET /health`, `GET /prices`. In Docker, nginx in the frontend container proxies `/api/` to the API service.

**API standalone scan mode (Railway):** When no shared filesystem exists, `api.py` runs its own MarketScanner → SignalEngine scan on startup (via FastAPI lifespan) and every 30 minutes. The in-memory `_cache` dict holds serialized signals, cycle count, market count, and last scan timestamp. `GET /signals` returns `{"status": "scanning"}` if no cache exists yet; falls back to `signal_history.jsonl` in local dev. `GET /health` includes `cache_age_seconds` and `data_source: "cache" | "file" | "empty"`. Scanner and SignalEngine are lazy-imported inside `_run_scan()` to avoid startup hang.

`GET /prices` — lazy-imports `pricer.get_ticker_prices()` at request time (not at startup). Returns `{asset: {price, change_24h}}` for BTC/ETH/SOL/XRP/HYPE/Gold/Silver. Results are cached in-memory for 60 seconds (`_prices_cache`). CoinGecko 429/timeout causes crypto prices to return None without raising; cache is only overwritten when at least one crypto price is non-null. On failure, stale crypto data is preserved and fresh commodity prices are merged. The lazy import is required: top-level import of pricer in api.py causes uvicorn to hang on startup (aiohttp + FastAPI interaction).

`GET /portfolio` — enriches positions with `current_price` (no_price or yes_price from in-memory cache or latest signal snapshot, matched by market_id) and `upnl = (current_price − entry_price) × shares`. If the position's market is not in the latest snapshot, both fields are null.

`GET /health` (bot_internal path) — normalizes bot snapshot field names: `"cycle"` → `"cycles_run"`, computes `"last_cycle_ago_seconds"` from `"last_cycle_at"` at request time. This ensures StatusBar.jsx receives the expected fields regardless of which data source is used.

**Dashboard components:**
- `TickerBar.jsx` — sticky bar below header; 30s auto-refresh via separate `useEffect`; each asset links to TradingView.
- `Portfolio.jsx` — stat cards include SVG sparklines (deterministic visual, seeded from market_id; not real data); positions table has Current Price + P&L columns.
- `StatusBar.jsx` — `status-dot-running` CSS class triggers green glow pulse animation.
- `BotPerformance.jsx` — Panel 1 (always visible). 8 perf stats (W/L, win rate, profit factor, best/worst trade, total P&L, avg duration, active since). AVG-DN ON/OFF badge with `?` tooltip.
- `LiveTrades.jsx` — Panel 2 (green accent, hidden when no positions). Category + Confidence columns; `row-win`/`row-loss` row tints; whole row clickable.
- `SignalsTable.jsx` — Panel 3. Category column. Accepts `positions` prop; shows only pending signals (not already in open positions). "Ends" column.
- `DeprecatedTrades.jsx` — Panel 4 (collapsible, collapsed by default). Category, ROI%, Duration columns. Win/Loss count in header. Sorted newest-first. Reason badges: RESOLVED / STOP LOSS / EXPIRED.
- `App.css` — trading terminal palette (`#0a0e1a` base); `row-win`/`row-loss` subtle tints; `cat-badge` per-category colors; CONFLICT `conflict-pulse` animation; HIGH/MEDIUM badge glow; mobile breakpoints at 768px / 480px.

### Data flow between modules

- `scanner.py` → produces `list[dict]` with keys: `market_id`, `question`, `yes_price`, `no_price`, `volume`, `liquidity`, `end_date`
- `signals.py` consumes that list, produces `list[Signal]` dataclasses; `Signal` includes `category` (CRYPTO/POLITICS/MACRO/SPORTS/TECH/OTHER) from `_detect_category()`
- `paper_trade.py` consumes `Signal` objects, persists to `logs/paper_trades.jsonl` (JSONL, append-only, `event=open|close`)
- `news_fetcher.py` — `NewsFetcher` fetches RSS feeds concurrently; `match_news_to_signal(signal, items)` returns top-3 matches; called in `_run_cycle()` before `evaluate_all()`
- `notifier.py` receives CONFLICT/NEWS_BOOST/HIGH signals, trade events, and cycle summary each cycle; sends Telegram messages if `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID` set; no-op otherwise
- `state_store.py` — SQLite key-value store; writes `signals`, `portfolio`, `health` after each cycle; DB at `/data/bot.db` → `logs/bot.db` fallback
- `internal_server.py` — `aiohttp.web` server on port 8001; serves 3 endpoints from shared in-memory state dict; started in `bot.run()`; `_FALLBACKS["portfolio"]` includes `closed_positions: []` so the API never receives a response without that key
- `live_trade.py` — drop-in replacement for `PaperTrader`; gated by `LIVE_TRADE=true`; CLOB execution stubbed pending real credentials
- `bot.py` owns the scheduler loop and wires everything together; `self.trader` is `LiveTrader` or `PaperTrader` depending on `LIVE_TRADE` env var

### Railway private networking

Bot exposes `GET /internal/{signals,portfolio,health}` on port 8001. API service reads from it when `BOT_INTERNAL_URL` is set. This avoids the shared-filesystem problem on Railway free tier.

```
API service  ──BOT_INTERNAL_URL──►  Bot service :8001
  /api/signals  → /internal/signals  (falls back to own scan)
  /api/portfolio → /internal/portfolio (falls back to file replay)
  /api/health   → /internal/health   (falls back to cache/file)
```

**Railway variable to set in API service:**
```
BOT_INTERNAL_URL=http://<bot-service-name>.railway.internal:8001
```
Find the service name in Railway dashboard → bot service → Settings → Service Name.

### Signal confidence pipeline

`SignalEngine.evaluate_all()` runs in four passes:
1. **Filter** — time window (3–30d), liquidity (>$5k), price bounds (0.05–0.95), sports exclusion
2. **Enrich** — `pricer.fetch_spot_prices()` fetches live spot; `_compute_confidence()` compares spot to question's dollar target → `CONFLICT | HIGH | MEDIUM | LOW`
3. **EV filter** — NO positions priced ≥0.85 require `HIGH` confidence AND spot >25% from target
4. **News boost** — `match_news_to_signal(s, news_items)` returns top-3 matches by keyword overlap; if best match age ≤ `NEWS_BOOST_MAX_AGE_MINUTES` (default 15), confidence is elevated to `NEWS_BOOST`

Sort key: `(confidence.sort_key, 0 if end_date_days in (0,7] else 1, -edge)` — SHORT_TERM signals (≤7 days) float to the top of each confidence tier.

`Signal` dataclass includes `end_date: str`, `end_date_days: float` (-1 = unknown), `category: str` (CRYPTO/POLITICS/MACRO/SPORTS/TECH/OTHER), `news_headline: str` (empty if no match), `news_age_minutes: int` (-1 if no match). All serialized in signal history, API cache, and paper trade log.

### News fetcher

`src/news_fetcher.py` — `NewsFetcher` class:
- Feeds: Reuters Top News, AP News (via rsshub), BBC, CoinTelegraph, Reuters Business
- `get_recent_news(max_age_minutes=30)` — async; auto-refreshes cache every `NEWS_CACHE_TTL_MINUTES=5` min; returns `list[NewsItem]`
- `match_news_to_signal(signal, news_items)` — extracts keywords from `signal.question` and feed headlines (4+ char, non-stopword, lowercase); returns top 3 items by overlap score (≥2 matches required)
- `_extract_keywords(text)` — shared helper used for both indexing and querying
- `feedparser` is imported lazily inside `_fetch_feed()` — no startup overhead if feeds unreachable

### Price enrichment details

`_detect_asset()` matches question text → asset name → `pricer.py` fetcher:
- Crypto: CoinGecko batch API (one HTTP call for all needed coins)
- Gold/Silver: Yahoo Finance `GC=F` / `SI=F` futures (undocumented endpoint, can break)
- `crude_oil`: always returns `None` (no free unauthenticated source)

Gold asset pattern excludes "Gold Card/Cards" and "gold medal" via negative lookahead. `(HIGH)` and `(LOW)` in question titles are parsed as direction markers by `_UPWARD_RE` / `_DOWNWARD_RE`.

### State persistence

All persistent files are resolved via `src/paths.py` → `get_data_dir()`:
- Returns `/data` if that directory exists and is writable (Railway persistent volume)
- Falls back to `logs/` (created if absent) for local dev

| File | Purpose |
|------|---------|
| `<data_dir>/paper_trades.jsonl` | Append-only trade log; replayed on startup to restore balance and open positions |
| `<data_dir>/session.json` | `{"date": "YYYY-MM-DD", "session_pnl": float}` — daily loss limit persists across restarts |
| `<data_dir>/signal_history.jsonl` | Per-cycle signal snapshots; rotated to last 1000 lines in bot.py |
| `<data_dir>/bot.db` | SQLite state store (signals/portfolio/health); read on startup for immediate API serving |
| `logs/bot.log` | Rotating log (10 MB, 7 days) — always in `logs/` |

`PaperTrader._load_positions()` replays the full JSONL from the beginning each startup to compute correct balance: opens subtract, closes add back stake+pnl.

### PAPER_TRADE mode flag

`PAPER_TRADE=true` (default) → paper trading active
`PAPER_TRADE=false` → observe-only (signals logged, no trades placed)
There is no live trading implementation.

## Test suite

`tests/` contains 84 unit tests covering the 9 critical bugs fixed 2026-03-14 plus confidence sizing:

| File | Tests | Covers |
|------|-------|--------|
| `tests/test_signals.py` | 53 | PAPER_TRADE flag, (HIGH)/(LOW) parsing, gold false-positives, sports filter, EV filter, sort order (NEWS_BOOST=1, HIGH=2, MEDIUM=3, LOW=4) |
| `tests/test_scanner.py` | 21 | Deduplication, balance restoration from JSONL, session P&L persistence |
| `tests/test_signals.py` (TestConfidenceSizing) | 10 | Flat/confidence mode sizing, CONFLICT=0, PaperTrader zero-size rejection |

All tests mock network calls. Run with `pytest tests/ -v`.

## Known open issues

See `AUDIT.md` for the full prioritized issue list. All YELLOW and G1/G2/G4/G5 items addressed. Position sizing: `SIGNAL_SIZING=confidence` + `SIGNAL_SIZE_HIGH/MEDIUM/LOW` (default all $1.0 for data collection). Averaging down: `AVERAGING_DOWN=true` + `AVERAGING_DOWN_MAX_TOTAL`. Pagination: `SCAN_MAX_PAGES=0` (unlimited). Notifications: `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`. Live trading: set `LIVE_TRADE=true` + API credentials (CLOB execution stubbed in `src/live_trade.py`).

## Commit rules

- Omit `Co-Authored-By:` lines from all commits
- After every commit, update `README.md` and `AUDIT.md` (append to audit log with fixed/open items and current health score RED/YELLOW/GREEN)
- After every commit, update `CLAUDE.md` as well. Specifically:
  - **Commands** — add any new scripts or entry points
  - **Architecture** — reflect any data flow or module-boundary changes
  - **Known open issues** — keep in sync with `AUDIT.md` YELLOW items that affect daily work
  - **Any new patterns or constraints** discovered during the work (e.g. API quirks, ordering requirements)
- After every commit, update `CONTEXT.md` as well. Specifically:
  - **Current State** — update date, trade counts, win/loss if known
  - **What's Working** — add any newly working features
  - **Known Issues** — sync with AUDIT.md
  - **Immediate Next Steps** — update to reflect what was just done and what's next
  - **Key Decisions Made** — add any new architectural decisions with rationale
- Every commit therefore touches at minimum: `CLAUDE.md`, `README.md`, `AUDIT.md`, `CONTEXT.md`, plus the actual code changes
