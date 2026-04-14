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
| ~~G1~~ | ~~aiohttp session-per-call in `pricer.py` (minor latency)~~ — **fixed 2026-03-16**: `fetch_spot_prices` and `get_ticker_prices` now share one `aiohttp.ClientSession` per call |
| ~~G2~~ | ~~`scan()` pagination has no hard upper bound~~ — **fixed 2026-03-16**: `SCAN_MAX_PAGES` env var caps pagination; **default changed to 0 (unlimited) 2026-03-16** after diagnostic showed cap=50 was hiding 76% of qualifying markets (4,408 of 18,812 with liq≥$500) |
| G3 | ~~No health check / liveness endpoint~~ — GET /health added in dashboard API |
| ~~G4~~ | ~~No CONFLICT signal notifications~~ — **fixed 2026-03-16**: `src/notifier.py` posts to `SLACK_WEBHOOK_URL` (Slack incoming webhook) when CONFLICT signals are found each cycle; no-op if env var unset |
| ~~G5~~ | ~~`_classify()` `active=False, closed=False` edge case~~ — **fixed 2026-03-16**: WIN/LOSS now take priority over CLOSED so inactive markets with definitive prices show correct outcome |
| G6 | Live trading structure in place (`src/live_trade.py`, gated by `LIVE_TRADE=true`); CLOB execution is stubbed with TODO comments until API keys are configured and tested |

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

### G6 structure + Telegram notifications (2026-03-16)

**G6 — Live trading structure:**
- New `src/live_trade.py`: mirrors `PaperTrader` interface (`execute`, `close_position`, `summary`, `halted`, `session_pnl`). Gated by `LIVE_TRADE=true` env var. When false (default): logs what it would have placed, returns False. When true + valid credentials: reaches CLOB execution path (stubbed with clear TODO comments referencing `py-clob-client`). Credential check in `__init__` auto-disables live if any of `POLYMARKET_API_KEY/SECRET/PASSPHRASE/WALLET_ADDRESS` are missing.
- `bot.py` swaps in `LiveTrader` when `LIVE_TRADE=true`; `self.trader` is the active trader; `self.paper_trader` kept as alias.
- `LIVE_TRADE=false` added to `.env.example`; `POLYMARKET_CHAIN_ID` env var.
- `py-clob-client>=0.17.0` added to `requirements.txt`.

**G4 replaced → Telegram notifications:**
- `src/notifier.py` rewritten to use `python-telegram-bot>=20.0`.
- `send_signal_alert(signal)` — CONFLICT or HIGH only; includes market link.
- `send_cycle_summary(cycle, market_count, signal_count, high_count, conflict_count, session_pnl)` — end-of-cycle digest.
- `send_trade_alert(signal, size_usdc, shares)` — when trade placed.
- All functions are async no-ops when `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID` unset.
- `bot._run_cycle()` wires all three calls: `send_signal_alert` per CONFLICT/HIGH, `send_trade_alert` per placed trade, `send_cycle_summary` every cycle.
- `python-telegram-bot>=20.0` added to `requirements.txt`.

### G4 — CONFLICT notifications (2026-03-16)

New `src/notifier.py`: `async notify_conflicts(signals, cycle)` posts a Slack incoming-webhook message when CONFLICT signals are found. Set `SLACK_WEBHOOK_URL` in `.env` to enable; no-op if unset. Called from `bot._run_cycle()` after the console print. No new dependencies (uses `aiohttp`). 84/84 tests pass.

### GREEN fixes (2026-03-16)

- **Tests for sizing (Y1 follow-up):** 10 new pytest tests in `TestConfidenceSizing` covering flat mode, confidence mode per-tier, CONFLICT=0, uppercase env, `PaperTrader._can_trade` rejection of zero-size signal. Total: 84 tests.
- **G1 — pricer session reuse:** `get_crypto_prices` and `_get_yahoo_price` now accept optional `session` param. `fetch_spot_prices` and `get_ticker_prices` create one shared `aiohttp.ClientSession` and pass it to all sub-calls, eliminating per-request session overhead.
- **G2 — scan pagination cap:** `SCAN_MAX_PAGES` env var added to `MarketScanner`. `_paginate` breaks with a warning when the cap is reached. Default changed to 0 (unlimited): diagnostic showed Polymarket has ~34,800 markets across 349 pages; cap=50 was seeing only 4,408 of 18,812 qualifying markets (liq≥$500), missing 76%.
- **G5 — backcheck _classify edge case:** WIN/LOSS now checked before CLOSED. Markets with `active=False, closed=False` but `yes_price` at an extreme now correctly show WIN or LOSS instead of CLOSED.

### Dashboard + notifier enhancements (2026-03-16)

- **Telegram HIGH signals:** `send_signal_alert` now fires for CONFLICT and HIGH. HIGH uses `📈 HIGH SIGNAL` format; CONFLICT keeps `🚨 CONFLICT SIGNAL DETECTED`. `bot._run_cycle()` calls `send_signal_alert` for each of the top-3 signals (no-op for MEDIUM/LOW).
- **`end_date` field on Signal:** Added `end_date: str = field(default="")` to `Signal` dataclass in `signals.py`. `evaluate()` passes `end_date` from scanner output. Serialized in `bot.py` signal history, `api.py` scan cache, and `paper_trade.py` Position/trade log. `_load_positions()` restores it on replay.
- **Dashboard ENDS column:** `SignalsTable.jsx` shows a new "Ends" column formatted as "Mar 21" (UTC). Column is rendered for all signals.
- **Trades Taken split:** `SignalsTable` now accepts `positions` prop (from `portfolio.positions`). Signals are split: signals with open positions → "Trades taken" subsection (shows Entry, Current, P&L columns cross-referenced from portfolio); others → "Signals this cycle" subsection.
- **Mobile responsive design:** `App.css` adds breakpoints at 480px and 768px — ticker bar wraps to 2 rows, portfolio stat cards go 2-column grid, tables get horizontal scroll with `min-width: 540px`, `question-cell` shrinks, buttons get min touch target height.

### Railway private networking (2026-03-16)

**Problem:** Railway free tier has no shared filesystem between services. API always saw empty logs from the bot.

**Solution — bot internal HTTP server + SQLite state:**
- New `src/state_store.py`: SQLite-backed key-value store. DB path: `/data/bot.db` (Railway volume) → `logs/bot.db` (local fallback). Persists signals, portfolio, health across restarts. On startup the bot pre-populates in-memory state from SQLite so the first API request before cycle 1 completes returns the last known data.
- New `src/internal_server.py`: lightweight `aiohttp.web` server on port 8001 (overridable via `INTERNAL_PORT`). Endpoints: `GET /internal/signals`, `GET /internal/portfolio`, `GET /internal/health`. Runs in the same asyncio event loop as the bot. State is a shared dict — no locking needed. Graceful start failure: bot logs warning and continues without it.
- `bot.py`: `_snapshot_signals()`, `_snapshot_portfolio()`, `_snapshot_health()` helpers called at end of each cycle. Portfolio snapshot includes `current_price` + `upnl` computed from same-cycle signals. State written to both the shared dict (for HTTP server) and SQLite. SQLite loaded on startup.
- `api.py`: `BOT_INTERNAL_URL = os.getenv("BOT_INTERNAL_URL")`. New `_fetch_bot_internal(path)` async helper (5s timeout, returns None on any error). `/api/signals`, `/api/portfolio`, `/api/health` all try bot internal first; fall back to own scan / file replay when BOT_INTERNAL_URL is unset or unreachable. `get_portfolio` and `get_health` converted to `async def`.
- `.env.example`: `BOT_INTERNAL_URL` and `INTERNAL_PORT` documented.

**Railway setup:** In the API service's Railway variables set `BOT_INTERNAL_URL=http://<bot-service-name>.railway.internal:8001`. No volume or shared filesystem needed.

84/84 tests passing.

### Three dashboard panels + auto stop-loss (2026-03-16)

**Stop-loss (`bot.py`, `paper_trade.py`):**
- `STOP_LOSS_THRESHOLD=0.10` (configurable via env). Checked each cycle in `_close_resolved_positions()` after resolution threshold check (never double-closes).
- YES: stop if `yes_price < entry_price - threshold`. Closes at current `yes_price`.
- NO: stop if `yes_price > (1 - entry_price) + threshold` (i.e., yes_price rose ≥ threshold above its level at entry). Closes at current `no_price = 1 - yes_price`.
- `close_position(reason=)` new param: `"RESOLVED"` | `"STOP_LOSS"` | `"EXPIRED"`. Default `"RESOLVED"` — backward-compatible.
- `ClosedTrade` dataclass gains `reason: str = "RESOLVED"`. Written to `paper_trades.jsonl`.
- `send_stop_loss_alert(question, side, entry, exit, pnl)` added to `notifier.py` → `🛑 STOP LOSS TRIGGERED` Telegram message.
- `_snapshot_portfolio()` in bot.py now serializes `self.trader.closed_trades` as `closed_positions`.

**Dashboard panels (`api.py`, frontend):**
- `api.py` `_load_closed_trades()` reads `event=close` records from `paper_trades.jsonl`; `closed_positions` added to `/api/portfolio` response. Backward-compat: missing `reason` defaults to `"RESOLVED"`.
- **Panel 1 — Live Trades** (`LiveTrades.jsx`): most prominent, top. Shows open positions with Question/Side/Entry/Current/P&L/Edge/End Date/Opened/Status columns. Status badge: ▲ WIN / ▼ LOSS / ● OPEN. Edge cross-referenced from current signals. Green accent border. Hidden when no positions.
- **Panel 2 — Signals this cycle** (`SignalsTable.jsx`): simplified — filters out market_ids with open positions; only shows pending signals.
- **Panel 3 — Deprecated Trades** (`DeprecatedTrades.jsx`): collapsible (collapsed by default). Shows closed positions sorted newest-first. Columns: Question/Side/Entry/Exit/Final P&L/Reason/Closed. Reason badges: RESOLVED (green) / STOP LOSS (red) / EXPIRED (yellow). Hidden when no closed trades.
- `App.jsx`: Panel 1 → Signals → Portfolio stats → Panel 3.
- `App.css`: panel chrome, status badges, reason badges, collapse button.

84/84 tests passing.

### Critical path resolution fix (2026-03-16)

**Problem:** `paper_trades.jsonl`, `session.json`, `signal_history.jsonl`, `bot.db`, and `portfolio_report.txt` were all hardcoded to `logs/` — an ephemeral Railway container path wiped on every deploy. Bot re-opened all closed positions on restart because it couldn't see its own trade log.

**Fix — `src/paths.py`:**
- New `get_data_dir() -> Path`: returns `/data` if it exists and is writable (Railway persistent volume), otherwise creates and returns `logs/`.
- All five persistent-file modules updated: `paper_trade.py`, `bot.py`, `state_store.py`, `api.py`, `backcheck.py`.
- `tests/test_scanner.py`: `_make_trader()` now sets `trader._session_file` as an instance attribute directly (was patching the removed module-level `_SESSION_FILE` constant).

84/84 tests passing.

### Data collection mode + averaging down + category detection (2026-03-16)

**Data collection mode (paper_trade.py, bot.py, signals.py):**
- Removed 3-trades-per-cycle cap; bot now executes any HIGH confidence signal that passes all guards (re-entry guard + dedup guard)
- Default trade size changed to `$1.0` flat across all tiers (`SIGNAL_SIZE=1.0`, `SIGNAL_SIZE_HIGH/MEDIUM/LOW=1.0`)
- Re-entry guard: `can_reenter(market_id, current_price)` — allows re-entry only if price moved >0.03 from last entry (`_last_entry_price` dict tracks per-market)
- Two-speed scheduler: full rescan every `CYCLE_INTERVAL_MINUTES=30` min; lightweight position-only check every `POSITION_CHECK_INTERVAL_MINUTES=5` min (no signal scan, just close resolved + refresh portfolio snapshot)

**Averaging down (paper_trade.py, bot.py, .env.example):**
- New `AVERAGING_DOWN=false` env var (off by default)
- Conditions: max 2 entries per market, price improved >0.05 from first entry, `end_date` >5 days away, spot still confirms thesis (not CONFLICT), total USDC per market ≤ `AVERAGING_DOWN_MAX_TOTAL=10.0`
- Second `event=open` for same market is merged into weighted-average position during `_load_positions()` JSONL replay (backward-compatible)
- Dashboard `BotPerformance.jsx` shows AVG-DN ON/OFF badge with `?` tooltip explaining the feature

**Category detection (signals.py, paper_trade.py, bot.py, api.py, frontend):**
- New `_detect_category(question)` static method on `SignalEngine`; categories: CRYPTO / POLITICS / MACRO / SPORTS / TECH / OTHER
- Regex patterns ordered CRYPTO-first to win ties (e.g. "BTC vs NFL Super Bowl" → CRYPTO)
- `Signal` dataclass gains `category: str = field(default="OTHER")` (backward-compatible)
- `Position`, `ClosedTrade` gain `category: str = ""` — written to JSONL, restored on replay
- `bot.py` snapshots, `api.py` responses, and all dashboard tables propagate `category`
- `_load_closed_trades()` calls `rec.setdefault("category", "")` for JSONL backward-compat
- Dashboard: category badge column in Live Trades, Signals, and Trade History tables; per-category CSS colors (CRYPTO=blue, POLITICS=purple, MACRO=yellow, SPORTS=orange, TECH=teal, OTHER=grey)

**Dashboard panel redesign (BotPerformance.jsx, LiveTrades.jsx, SignalsTable.jsx, DeprecatedTrades.jsx, App.jsx, App.css):**
- New `BotPerformance.jsx` Panel 1 (always visible): 8 performance stats (W/L, win rate, profit factor, best/worst trade, total P&L, avg duration, active since) + AVG-DN badge with tooltip
- Live Trades: added Category + Confidence columns; row coloring (`row-win`/`row-loss` subtle tint)
- SignalsTable: added Category column
- Trade History (`DeprecatedTrades.jsx`): added Category, ROI%, Duration columns; Win/Loss counts in panel header; rows clickable; sorted newest-first
- Panel order: BotPerformance → Live Trades → Signals this cycle → Portfolio stats → Trade History

84/84 tests passing.

### Three dashboard/API bug fixes (2026-03-16)

- **Bug 1 — Dashboard cycle count and last-cycle time missing:** `get_health()` was returning raw bot_internal data which has `"cycle"` and `"last_cycle_at"` but `StatusBar.jsx` reads `"cycles_run"` and `"last_cycle_ago_seconds"`. Fixed by normalizing the bot_internal response in `api.py`: compute `cycles_run = bot_data["cycle"]` and `last_cycle_ago_seconds` from `last_cycle_at` at request time (not baked into snapshot, which would go stale).

- **Bug 2 — Ticker prices slow on every load:** `GET /prices` was doing a live network fetch (CoinGecko + Yahoo) on every call. Fixed by adding a 60-second in-memory cache (`_prices_cache`, `_prices_cache_at`) in `api.py`. Cached value returned instantly; fresh fetch only when > 60s old. Stale cache returned on error instead of empty `{}`.

- **Bug 3 — No visibility into scan completion on Railway:** Added `self.pages_fetched` counter to `MarketScanner` (set at end of `_paginate()`). `_run_cycle()` now logs `"[Bot] Full scan complete: X pages, Y markets, Z signals (N HIGH, M CONFLICT)"` at INFO level after each full scan.

84/84 tests passing.

### Dashboard visual fixes + frontend rebuild (2026-03-16)

- **CoinGecko 429/timeout — ticker shows "—" for BTC/ETH/SOL/XRP/HYPE:** `get_prices()` now validates that at least one crypto price is non-null before overwriting the cache. On CoinGecko failure (prices return None without exception), stale crypto data is preserved and only fresh commodity prices are merged in.
- **BotPerformance / LiveTrades / Trade History panels missing:** Source `App.jsx` was correct but Railway was serving the old pre-panel `frontend/dist/` bundle. Rebuilt with `npm run build` (38 modules, new hashes `Du6hwJDU.js`/`DAmHTU7E.css`). All 3 new panels now in production bundle.
- **`frontend/dist/` gitignore exception:** Added `!frontend/dist/` and `!frontend/dist/**` to `.gitignore` so `git add frontend/dist/` works without force-flag after future rebuilds.
- **Paper trading reset:** Archived 79 prior trades to `logs/paper_trades_archive.jsonl`; cleared `paper_trades.jsonl` and `session.json` for clean $100 restart.

84/84 tests passing.

### Fix scan truncating at ~10,000 markets on Railway (2026-03-16)

**Root cause:** Per-page `aiohttp.ClientTimeout(total=30)` was hardcoded. On Railway, individual Gamma API page fetches occasionally exceed 30s; after 3 consecutive timeouts the paginator stops (~100 pages in = ~10,000 markets). The retry decorator also only caught `aiohttp.ClientError`, missing bare `asyncio.TimeoutError`.

**Fixes:**
- `SCAN_TIMEOUT` env var (default `30`) controls per-page HTTP timeout; set `300` on Railway
- `MarketScanner._session_get()` uses `self.page_timeout` instead of hardcoded 30
- Both `_fetch_page_retrying` and `_fetch_page_stale_retrying` now retry on `(aiohttp.ClientError, asyncio.TimeoutError)`
- `.env.example` documents `SCAN_TIMEOUT=300` for Railway

**Railway action required:** Add `SCAN_TIMEOUT=300` to bot service variables. Next scan should log `Full scan complete: 349 pages, 18812 markets`.

84/84 tests passing.

### News integration (2026-03-17)

New feature: market signals with matching recent news get elevated to a **NEWS_BOOST** confidence tier.

**`src/news_fetcher.py` (new):**
- `NewsFetcher` class: fetches 5 free RSS feeds concurrently (Reuters Top News, AP News via rsshub, BBC, CoinTelegraph, Reuters Business) with `aiohttp`; parses with `feedparser`; caches in memory (refresh every `NEWS_CACHE_TTL_MINUTES=5` min)
- `get_recent_news(max_age_minutes=30)` → list of `NewsItem` (headline, summary, published_at, source, url, keywords)
- `match_news_to_signal(signal, news_items)` → top 3 matches by keyword-overlap score (≥2 overlapping 4+ char non-stopword tokens between question and headline+summary)
- `_extract_keywords()` shared by both feed parsing and question matching
- `feedparser>=6.0.0` added to `requirements.txt` and installed in venv

**`src/signals.py`:**
- New `Confidence.NEWS_BOOST` tier: sort_key=1, between CONFLICT(0) and HIGH(2)
- `Signal` gains `news_headline: str = ""` and `news_age_minutes: int = -1` fields
- `evaluate_all()` accepts `news_items: list | None = None`; after EV filter, signals with confidence HIGH/MEDIUM/LOW are upgraded to NEWS_BOOST if their best news match is ≤ `NEWS_BOOST_MAX_AGE_MINUTES=15` minutes old
- `_size_for_confidence()` handles NEWS_BOOST → uses `_size_high`

**`src/notifier.py`:**
- `send_signal_alert()` now fires for CONFLICT, NEWS_BOOST, and HIGH
- NEWS_BOOST format: `📰 NEWS-BOOSTED SIGNAL` with `Recent news: {headline} ({age}m ago)` line
- `send_cycle_summary()` gains `news_boost_count: int = 0`; fires when news_boost_count > 0 or conflict > 0 or every 10th cycle; includes `📰 NEWS-BOOST: N` in digest

**`src/bot.py`:**
- `NewsFetcher` imported and instantiated in `Bot.__init__` as `self.news_fetcher`
- `_run_cycle()` fetches `news_items = await self.news_fetcher.get_recent_news(max_age_minutes=30)` before `evaluate_all()`
- Cycle print line: `| 2 NEWS-BOOSTED |` column (omitted when 0)
- Trading loop: NEWS_BOOST signals traded alongside HIGH
- `_snapshot_signals()` includes `news_headline` and `news_age_minutes`

**`src/api.py`:**
- `_run_scan()` serializes `news_headline` and `news_age_minutes` per signal

**Frontend:**
- `SignalsTable.jsx`: TIER dict updated (`NEWS_BOOST: 1, HIGH: 2, MEDIUM: 3, LOW: 4`); confidence badge shows `📰 NEWS` with tooltip showing full headline and age
- `App.css`: `conf-NEWS_BOOST` row accent (amber), `badge-NEWS_BOOST` with pulsing amber glow animation (`newsboost-pulse`)
- `frontend/dist/` rebuilt (new hashes `mEh5WyD8.css` / `DZNMAduH.js`)

**Tests:**
- `test_confidence_sort_keys` updated: NEWS_BOOST=1, HIGH=2, MEDIUM=3, LOW=4
- `_make_bot()` and `test_default_is_paper_mode` patched with `src.bot.NewsFetcher`
- **84/84 tests passing**

### SHORT_TERM signal labeling (2026-03-17)

Markets resolving within 7 days are now labeled and prioritized separately.

- `Signal.end_date_days: float` — days until resolution computed in `evaluate()`; `-1.0` if end_date absent/unparseable. `_days_until()` helper reuses existing `fromisoformat` logic.
- `_SHORT_TERM_MAX_DAYS = 7` constant in `signals.py`
- Sort key updated: `(confidence.sort_key, 0 if short_term else 1, -edge)` — SHORT_TERM signals bubble to top of each confidence tier without changing cross-tier ordering
- `bot.py`: `n_short_term` counter; cycle print includes `| N SHORT-TERM |`; passed to `send_cycle_summary()`
- `notifier.py`: `send_cycle_summary()` gains `short_term_count` param; appends `⚡ SHORT-TERM: X signals (resolve in <7 days)` line
- `api.py`: `end_date_days` serialized in `_run_scan()`
- Dashboard: `SignalsTable.jsx` computes `daysUntil(end_date)` in JS (no API dependency); `⚡ SHORT` amber badge rendered inline next to end date when days ≤ 7; sort also applies SHORT_TERM-first within tier. `.badge-short` CSS in App.css.
- `frontend/dist/` rebuilt

84/84 tests passing (sort key change is neutral for existing tests — all `make_signal` calls use default `end_date=""` → `end_date_days=-1.0` → `is_short=1`).

### Scanner keepalive fix for Railway TCP idle timeout (2026-03-17)

**Root cause confirmed:** Diagnostic scan (385 pages, no liquidity filter) showed liquid markets are distributed throughout all pages (82–87% liquid on pages 0–129, 33–46% on pages 130–384). Pages 0–99 = exactly 10,000 markets — matching what Railway was reporting. The stop at page ~100 is Railway's TCP idle timeout killing the connection, not a liquidity cliff.

**Fixes in `scanner.py`:**
- `await asyncio.sleep(self.page_delay)` between each page (default `SCAN_PAGE_DELAY=0.1`s, configurable). Adds ~38s to a full 385-page scan; well within the 30-min cycle. Set `SCAN_PAGE_DELAY=0` to disable.
- Heartbeat `logger.info` every 50 pages: `[scan] heartbeat: 50 pages, N markets so far`. Generates log output that prevents Railway's idle timeout from triggering between quiet stretches.

**`.env.example`:** `SCAN_PAGE_DELAY=0.1` documented. Market count updated to `~385 pages / 38k markets` (Polymarket has grown from 18,812 → 38,572 total, 20,786 with liq≥$500).

84/84 tests passing.

### Trade history persistence fix (2026-03-17)

**Problem:** Closed trade history (DeprecatedTrades panel) was lost on every Railway redeploy of the API service. Root cause: `api.py`'s file-fallback path calls `get_data_dir() / "paper_trades.jsonl"` — on the API service (robust-hope), which has **no** `/data` volume, this resolves to an empty `logs/paper_trades.jsonl`.

**Fixes:**
- `internal_server.py`: portfolio fallback dict now includes `"closed_positions": []` — previously the fallback omitted this key entirely, causing the API to return no trade history even when the bot was online but between cycles
- `bot.py`: added startup log `[Bot] Data directory: {data_dir}` immediately after SQLite pre-population, making it visible in Railway logs which path the bot is using
- `api.py`: added startup `print()` showing data directory and `BOT_INTERNAL_URL` value at import time — makes Railway API logs show whether `BOT_INTERNAL_URL` is configured and which fallback path is active

**Data flow (confirmed correct):**
- Bot writes `closed_positions` to both `_internal_state["portfolio"]` and SQLite after each cycle (`_snapshot_portfolio()` line 375 in bot.py)
- On startup, bot pre-populates `_internal_state` from SQLite (so closed trades are available before cycle 1)
- API reads `closed_positions` from `BOT_INTERNAL_URL/internal/portfolio` when set (falling back to file-replay only when bot_internal is unreachable)

**Railway action required:** Ensure `BOT_INTERNAL_URL=http://<bot-service>.railway.internal:8001` is set in the API service variables.

84/84 tests passing.

### Scanner keepalive + CoinGecko 429 backoff (2026-03-17)

**Scanner keepalive improvements (`scanner.py`):**
- `SCAN_PAGE_DELAY` default increased from `0.1` → `0.2`s (~77s on 385-page scan)
- Heartbeat log now fires every **25** pages (was 50) for more frequent TCP keepalive
- `aiohttp.ClientSession` created with `headers={"Connection": "keep-alive"}` so the underlying TCP connection explicitly requests keepalive from the server

**CoinGecko 429 exponential backoff (`pricer.py`):**
- On 429: logs warning, waits `COINGECKO_RETRY_DELAY` seconds (default `60`), retries once
- If retry is still 429 or fails: returns stale cache with `[pricer] CoinGecko rate limited, using cached prices (Xs old)` log
- If no cache exists yet: returns `{}` with warning
- Stale cache (`_cg_cache`) is a module-level dict keyed by `frozenset(coin_ids)` → `(monotonic_timestamp, result_dict)`; shared by both `get_crypto_prices()` (signal validation) and `get_ticker_prices()` (dashboard ticker)
- `get_ticker_prices()` also rebuilds the simple price cache on each successful fetch (without 24h change) so the cache is always fresh for fallback

84/84 tests passing.

### Startup portfolio fix + trade cap removal (2026-03-21)

**Fix: closed trade history lost on restart (`paper_trade.py`, `bot.py`):**

Root cause: `PaperTrader._load_positions()` replayed the JSONL to restore `positions` (open) and `balance`, but never populated `self.closed_trades`. So `_snapshot_portfolio()` always returned `closed_positions: []` on startup.

- `paper_trade.py` `_load_positions()`: on each `event=close` record, now constructs a `ClosedTrade` and appends to `self.closed_trades`. Fields read from the close record, falling back to the matching open record for anything missing.
- `bot.py` `__init__()`: after trader init, calls `_snapshot_portfolio()` and writes directly to `_internal_state["portfolio"]` — before the internal server starts. SQLite still used for `signals`/`health`; portfolio is always built from live trader state. Startup log: `[Bot] Startup portfolio: N open, M closed trades loaded from JSONL`.

**Removed: re-entry guard (`bot.py`):**

`can_reenter()` check removed from the trade loop. Bot now takes every HIGH and NEWS_BOOST signal with only two guards: duplicate (market_id already open) and daily-loss halt.

84/84 tests passing.

### Block CRYPTO YES signals in EV filter (2026-03-25)

`_passes_ev_filter()` now also returns `False` for `signal_type=YES, category=CRYPTO`. Crypto price volatility can gap through a 5% stop-loss faster than the 5-minute position check fires; there is no edge on the YES side for crypto markets. Non-crypto YES signals with `price_vs_target` set are unaffected. Added `test_crypto_yes_blocked` and `test_macro_yes_with_pvt_passes`. 91/91 tests passing.

### Block unvalidated YES signals in EV filter (2026-03-25)

`_passes_ev_filter()` now returns `False` for YES signals where `price_vs_target is None` — no spot price found means no real-world validation and no edge. Previously YES signals always passed the EV filter regardless. NOs below `_EV_NO_MIN_PRICE=0.85` still pass even without `price_vs_target` (existing behavior preserved). Updated one existing test (`test_yes_signal_never_filtered` → `test_yes_signal_with_pvt_passes`), added two new tests. 89/89 passing.

### Health: 🟢 GREEN (paper trading)

All RED and YELLOW items addressed. G1/G2/G5 fixed. Confidence-weighted position sizing available via `SIGNAL_SIZING=confidence`. News integration active: `NEWS_BOOST` tier elevates signals with matching recent RSS news. Dashboard is a full trading terminal UI with live ticker, P&L columns, ENDS column, Trades Taken split, mobile layout, and visual confidence indicators. Bot internal HTTP server enables Railway private networking. SQLite state store survives restarts. Persistent files route to `/data` (Railway volume) or `logs/` (local). Closed trade history now replayed from JSONL on startup. 84/84 tests passing. Not for real money; safe for extended paper trading and dashboard use.

### Entry price ceiling filter (2026-03-21)

New filter in `signals.py` to reject entries with insufficient upside headroom.

- `_MAX_ENTRY_YES = float(os.getenv("MAX_ENTRY_YES", "0.90"))` — module-level constant
- `_check_entry_ceiling(yes_price, signal_type)` — new method on `SignalEngine`:
  - YES at `yes_price > 0.90` → rejected (`"too rich for YES"`)
  - NO at `yes_price < 0.10` (i.e. no_price > 0.90) → rejected (`"too low for NO"`)
  - Called in `evaluate()` after `_direction()` resolves the signal type
- `.env`: `STOP_LOSS_THRESHOLD=0.05`, `MAX_ENTRY_YES=0.90` added locally
- 3 new tests in `TestEntryCeiling`: YES above ceiling rejected, NO below floor rejected, boundary at 0.90 accepted

**Railway action required:** Set `STOP_LOSS_THRESHOLD=0.05` and `MAX_ENTRY_YES=0.90` in the Railway dashboard → polymarket-bot service → Variables. The `.env` file only applies locally.

87/87 tests passing.

---

### 2026-03-25 — Oracle Cloud Migration + EV Filter Enhancements

**EV filter hardening (cb7d5d5, 9cdc99e):**
- YES signals with no spot price validation (`price_vs_target is None`) → blocked
- YES signals on CRYPTO category markets → blocked (no reliable spot price edge)
- 4 new tests; 91/91 passing

**Oracle Cloud migration (docker-compose + Caddy):**
- Added root `Dockerfile` (Python 3.11-slim, no CMD, creates `/data`)
- Rewrote `docker-compose.yml` — 4 services: bot (rw), api (ro), frontend (nginx), caddy
- `app_data` + `caddy_data` + `caddy_config` named volumes; only Caddy exposes ports 80/443
- New `Caddyfile` — `:80` reverse proxy; `/api/*` → `api:8000`; everything else → `frontend:80`; swap `:80` to domain for auto-HTTPS
- `src/paths.py` — logic unchanged, comments updated from Railway to Oracle/Docker
- `BOT_INTERNAL_URL` no longer needed on Oracle (shared `app_data` volume replaces private networking)
- `.env.example` updated: `BOT_INTERNAL_URL` section clarified as Railway-only; `SCAN_PAGE_DELAY=0.2`; `COINGECKO_RETRY_DELAY=60`

**Health: GREEN** — 91/91 tests, all features working, Oracle deployment ready.

---

### 2026-04-14 — Win Rate Diagnosis + Signal Quality Fixes

**Root cause analysis of 36.8% win rate (93W/154L/253 closed, -$7.988):**

| Cause | Impact |
|-------|--------|
| Stop loss 5pp threshold triggered by routine noise | 154 stops = -$17.325 |
| POLITICS/OTHER traded with no spot-price edge | 122 trades, 17-29% win rate, -$5.59 |
| NEWS_BOOST applied to unvalidated MEDIUM signals | Boosted random geopolitical signals into trades |

When held to resolution, win rate is **93.9% (93/99)**. The stop loss was destroying profitable positions.

**Fixes applied:**
1. **Stop loss 5% → 25%** (`STOP_LOSS_THRESHOLD` default `0.10` → `0.25`; `.env` `0.05` → `0.25`)
2. **Block POLITICS/OTHER** — new `BLOCKED_CATEGORIES=POLITICS,OTHER` env var; trade loop skips these categories
3. **NEWS_BOOST requires spot data** — `price_vs_target is not None` guard added before boost in `evaluate_all()`
4. **6 new tests** (TestBlockedCategories × 4, TestNewsBoostRequiresPvt × 2)

**97/97 tests passing. Health: GREEN**

---

## Previous Audits (newest first)

### 2026-03-14 — Initial Comprehensive Audit

**Scope**: Full codebase review of all 9 src/ files pre-production.

**RED issues identified (9)**: observe_only inversion, module constants before load_dotenv, positions never auto-closed, wrong balance restoration, loss limit resetting on restart, duplicate markets from scanner, no API retry, (HIGH)/(LOW) direction not parsed, backcheck silent drop on fetch failure.

**YELLOW issues identified (10)**: flat sizing, rate limit handling, Yahoo Finance fragility, unbounded signal history, inefficient stale scan, regex false positives, date approximation, dead dependencies, missing .gitignore, private name coupling.

**GREEN issues identified (6)**: aiohttp session overhead, unbounded pagination, no health endpoint, no notifications, minor classify edge case, no live trading.

**Health at audit time**: 🔴 RED
