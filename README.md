# Polymarket Trading Bot

An async Python bot for scanning, analyzing, and (paper) trading prediction markets on [Polymarket](https://polymarket.com).

## Project Structure

```
.
├── src/
│   ├── bot.py           # Orchestrator & entry point
│   ├── scanner.py       # Market discovery, filtering, deduplication
│   ├── signals.py       # Edge calculation, price enrichment, trade signals
│   ├── paper_trade.py   # Simulated execution, P&L tracking, session persistence
│   ├── pricer.py        # Live spot price fetching (CoinGecko + Yahoo Finance)
│   ├── correlator.py    # Detects monotonicity violations across related markets
│   ├── resolver.py      # Finds stale markets (expired but still trading)
│   ├── backcheck.py     # Portfolio review tool: P&L by position
│   ├── api.py           # Read-only FastAPI dashboard backend
│   └── news_fetcher.py  # RSS feed fetcher + NEWS_BOOST signal matching
├── frontend/            # React + Vite dashboard (signals, portfolio, status)
├── logs/
│   ├── bot.log              # Rotated runtime log
│   ├── paper_trades.jsonl   # Full trade history (open + close events)
│   ├── signal_history.jsonl # Per-cycle signal snapshots
│   ├── session.json         # Today's session P&L (persists across restarts)
│   └── portfolio_report.txt # Latest backcheck output
├── .env.example         # Config template
└── requirements.txt     # Python dependencies
```

## Modes

| Mode | `PAPER_TRADE` | Behaviour |
|------|--------------|-----------|
| Paper Trade | `true` (default) | Simulates trades, tracks P&L, auto-closes resolved positions |
| Observe Only | `false` | Scans and logs signals only — no trades placed |

## Cycle Pipeline

Each cycle runs in this order:

```
1. Auto-close resolved positions (paper mode only)
   └─ Fetches current yes_price for each open position
   └─ Closes: YES if yes_price >= 0.95 | NO if yes_price <= 0.05

2. MarketScanner.scan()
   └─ Paginate Gamma API with per-page retry (3 attempts, exponential backoff)
   └─ Deduplicate by market_id

3. NewsFetcher.get_recent_news()
   └─ Fetch 5 RSS feeds concurrently (Reuters, AP, BBC, CoinTelegraph, Reuters Business)
   └─ Cache 5 minutes; return items published within the last 30 minutes

4. SignalEngine.evaluate_all()
   └─ Filter: time window (3–30d), liquidity (>$5k), price bounds (0.05–0.95), no sports
   └─ Enrich: fetch live spot prices, compute confidence (CONFLICT/HIGH/MEDIUM/LOW)
   └─ News boost: HIGH/MEDIUM/LOW signals with matching news < 15 min old → NEWS_BOOST
   └─ Sort: CONFLICT → NEWS_BOOST → HIGH → MEDIUM → LOW, then by edge

5. PaperTrader.execute() — HIGH and NEWS_BOOST confidence; re-entry guard; averaging-down if AVERAGING_DOWN=true
```

## Confidence Tiers

| Tier | Sort | Meaning |
|------|------|---------|
| `CONFLICT` | 0 | Signal contradicts where spot price currently sits — potential mispricing |
| `NEWS_BOOST` | 1 | Price-confirmed signal + matching RSS news < 15 min old |
| `HIGH` | 2 | Signal confirmed, spot > 15% away from target |
| `MEDIUM` | 3 | Signal confirmed, spot 5–15% from target |
| `LOW` | 4 | Signal confirmed but target very close to spot (< 5%) |

CONFLICT and NEWS_BOOST are never traded as paper positions (CONFLICT size = 0; NEWS_BOOST follows HIGH sizing). Both trigger Telegram alerts.

## Signal Direction Detection

The engine parses question text to determine expected direction:
- `(HIGH)` / `above` / `exceed` / `higher` / `reach` / `over` → upward
- `(LOW)` / `below` / `dip` / `drop` / `under` → downward

False positives excluded from gold detection: "Gold Card/Cards", "gold medal".

## Setup

```bash
# 1. Create and activate virtual environment
python -m venv venv
source venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env
# Edit .env — all params are optional, defaults work out of the box

# 4. Run (paper trade mode by default)
python -m src.bot

# 5. Check portfolio P&L
python -m src.backcheck

# 6. Find correlation mispricings
python -m src.correlator

# 7. Find stale/unresolved markets
python -m src.resolver

# 8. Run test suite (no network calls, all mocked)
python -m pytest tests/ -v
```

## Dashboard (read-only)

The dashboard shows the last cycle’s signals, open positions, balance, and bot status.

**Oracle Cloud (recommended):** Run `docker compose up -d` on the server. Four containers (bot, api, frontend, caddy) share an `app_data` named volume at `/data` — no `BOT_INTERNAL_URL` needed. Caddy handles reverse proxying; swap `:80` to a domain in `Caddyfile` for auto-HTTPS via Let’s Encrypt.

**Local / Docker:** When `BOT_INTERNAL_URL` is unset the API falls back to reading log files the bot writes (`signal_history.jsonl`, `paper_trades.jsonl`). It also runs its own background scan (30-min TTL) so it works standalone without the bot running.

**Run locally (from repo root):**

```bash
# Terminal 1 — API (run from repo root so logs/ is available; --reload-dir src avoids venv reload storms)
python -m uvicorn src.api:app --reload --reload-dir src --port 8000

# Terminal 2 — React frontend
cd frontend && npm install && npm run dev
```

Open [http://localhost:3000](http://localhost:3000). The frontend proxies `/api` to the API.

**Dashboard features:**
- **Live ticker bar** — BTC, ETH, SOL, XRP, HYPE, Gold, Silver prices with 24h % change, refreshed every 30 seconds. Prices cached server-side for 60 seconds — instant on subsequent loads. Each asset links to TradingView.
- **Panel 1 — Bot Performance** — always visible. Win/loss, win rate, profit factor, best/worst trade, total P&L, avg hold duration, active since. AVG-DN badge.
- **Panel 2 — Live Trades** — open positions with Category/Confidence/Entry/Current/P&L/Edge/End Date/Status (▲ WIN / ▼ LOSS / ● OPEN). Row coloring for wins/losses. Hidden when no positions.
- **Panel 3 — Signals this cycle** — pending signals (excludes any already in an open position). Category column. CONFLICT badge pulses. ENDS column.
- **Panel 4 — Trade History** — collapsible list of closed trades. Category, ROI%, Duration columns. Win/Loss counts in header. Reason badges: RESOLVED / STOP LOSS / EXPIRED. Hidden when empty.
- **Telegram alerts** — CONFLICT, NEWS_BOOST, and HIGH signals trigger instant Telegram messages. NEWS_BOOST alerts include the matching headline and age. Trade placement and cycle summaries (conflict/news-boost cycles + every 10th) also sent. Set `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` in `.env` to enable.
- **Portfolio P&L** — positions table shows live `Current Price` and `P&L` columns (from latest signal snapshot); stat cards include sparkline indicators.
- **Status bar** — glowing green dot when bot is running.
- **Mobile responsive** — ticker bar wraps to 2 rows, stat cards stack to 2-column grid, tables scroll horizontally at ≤768px.

**Deploy with Docker Compose (Oracle Cloud):**

```bash
# On the Oracle Cloud VM (copy .env first):
docker compose up -d

# Enable auto-HTTPS: replace :80 with your domain in Caddyfile, then:
docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
```

The compose stack runs four containers (bot + api + frontend + caddy). The bot and api share the `app_data` named volume at `/data` — no `BOT_INTERNAL_URL` needed.

## Configuration

All settings via `.env` (read after startup — overrides apply correctly):

| Variable | Default | Description |
|----------|---------|-------------|
| `PAPER_TRADE` | `true` | `true` = paper trade, `false` = observe only |
| `CYCLE_INTERVAL_MINUTES` | `30` | Minutes between cycle starts |
| `SIGNAL_MIN_DAYS` | `3` | Minimum days until market resolution |
| `SIGNAL_MAX_DAYS` | `30` | Maximum days until market resolution |
| `SIGNAL_MIN_LIQUIDITY` | `5000` | Minimum market liquidity in USDC |
| `SIGNAL_TOP_N` | `20` | Top N signals to return each cycle |
| `SIGNAL_POOL_SIZE` | `100` | Candidate pool size before EV filter |
| `SIGNAL_SIZE` | `1.0` | USDC per paper trade (flat mode default; $1 for data collection) |
| `SCANNER_MIN_DAYS_OUT` | `5` | Scanner excludes markets resolving sooner |
| `MIN_LIQUIDITY` | `500` | Scanner minimum liquidity filter |
| `PAPER_BALANCE` | `100.0` | Starting balance for paper trading (API dashboard uses this for display) |
| `SIGNAL_SIZING` | `flat` | `flat` = same size for all tiers; `confidence` = scale by HIGH/MEDIUM/LOW |
| `SIGNAL_SIZE_HIGH` | `1.0` | USDC per trade for HIGH confidence (when `SIGNAL_SIZING=confidence`) |
| `SIGNAL_SIZE_MEDIUM` | `1.0` | USDC for MEDIUM (when `SIGNAL_SIZING=confidence`) |
| `SIGNAL_SIZE_LOW` | `1.0` | USDC for LOW (when `SIGNAL_SIZING=confidence`); CONFLICT = 0, not traded |
| `POSITION_CHECK_INTERVAL_MINUTES` | `5` | Lightweight position-only check interval (no signal scan) |
| `AVERAGING_DOWN` | `false` | Enable second-entry averaging down for open positions |
| `AVERAGING_DOWN_MAX_TOTAL` | `10.0` | Max total USDC per market across all entries |
| `NEWS_CACHE_TTL_MINUTES` | `5` | How often to refresh the news cache |
| `NEWS_BOOST_MAX_AGE_MINUTES` | `15` | News must be this fresh to trigger NEWS_BOOST |
| `NEWS_MAX_AGE_MINUTES` | `120` | Oldest news item age used for matching at all |
| `NEWS_FETCH_TIMEOUT` | `10` | Per-feed HTTP timeout in seconds |
| `BLOCKED_CATEGORIES` | `POLITICS,OTHER` | Never trade signals in these categories — no spot-price edge; comma-separated |
| `DISABLE_YAHOO_COMMODITIES` | — | Set to `true` to skip gold/silver prices (Yahoo API can fail outside market hours) |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

## P&L Mechanics

- **Shares-based**: buying YES at price `p` with `s` USDC gives `s/p` shares
- **Profit**: `(exit_price - entry_price) × shares`
- **Balance**: restored correctly across restarts by replaying full trade log
- **Session P&L**: persists to `logs/session.json`, keyed by date — daily loss limit survives restarts
- **Daily loss limit**: `$-10` — halts trading for the day if breached

## Audit Status

See [AUDIT.md](AUDIT.md) for current health status and open issues.
