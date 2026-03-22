# Polymarket Bot — Claude Chat Context

> **Keep this file open in the first message of every new Claude conversation.**
> It is updated on every commit alongside README.md, AUDIT.md, CLAUDE.md.

---

## What This Project Is

An async Python bot that scans all ~38,000 Polymarket prediction markets every 30 minutes,
scores them by confidence (using live spot prices + RSS news), and paper-trades HIGH and
NEWS_BOOST signals at $1/trade. A React dashboard shows live signals, open positions,
trade history, and bot status. Running 24/7 on Railway. Not yet live trading — collecting
data to validate the signal engine before risking real money.

---

## Current State (updated 2026-03-21)

- **Bot status:** Running on Railway 24/7, paper trading
- **Trade size:** $1.00 per trade (flat mode, data-collection phase)
- **Active since:** Mar 16, 2026
- **Trades taken:** 91 total JSONL lines, 45 closed
- **Win/loss/rate:** 71.1% (32W / 13L)
- **Dashboard:** https://robust-hope-production-9dbe.up.railway.app
- **GitHub:** https://github.com/yashdeeptehlan/polymarket-bot
- **Test suite:** 87/87 passing

---

## Architecture

Two-speed async pipeline (single process, one Railway service for bot + one for API/frontend):

```
Every 30 min (full cycle):
  _close_resolved_positions()    ← auto-close YES ≥0.95, NO ≤0.05, stop-loss
      ↓
  MarketScanner.scan()           ← 385 pages, ~38k markets, 0.2s inter-page delay
      ↓                             heartbeat every 25 pages, Connection: keep-alive
  NewsFetcher.get_recent_news()  ← 5 RSS feeds cached 5 min, items ≤30 min old
      ↓
  SignalEngine.evaluate_all()    ← filter → enrich (CoinGecko/Yahoo) → EV filter
      ↓                             → NEWS_BOOST pass → sort
  PaperTrader.execute()          ← HIGH + NEWS_BOOST; duplicate guard + loss halt only

Every 5 min (position check):
  _close_resolved_positions()    ← close/stop-loss only, no signal scan
  _snapshot_portfolio()          ← refresh internal state for API
```

**Confidence tiers (sort order):**
| Tier | Sort | Meaning |
|------|------|---------|
| CONFLICT | 0 | Spot contradicts market price — potential mispricing |
| NEWS_BOOST | 1 | Confirmed signal + matching RSS news < 15 min old |
| HIGH | 2 | Confirmed, spot > 15% from target |
| MEDIUM | 3 | Confirmed, spot 5–15% from target |
| LOW | 4 | Confirmed, spot < 5% from target |

**Railway services:**
- `polymarket-bot` — bot process + internal HTTP server on port 8001; `/data` volume
- `robust-hope` — FastAPI (`src/api.py`) + React frontend (nginx); no volume, reads from bot via `BOT_INTERNAL_URL`

**Key data files (on Railway `/data/` volume, falls back to `logs/` locally):**
- `paper_trades.jsonl` — append-only trade log; replayed on startup to restore state
- `session.json` — daily loss limit P&L, persists across restarts
- `signal_history.jsonl` — per-cycle signal snapshots (last 1000 lines)
- `bot.db` — SQLite state store (signals/portfolio/health for fast API startup)

---

## Key Decisions Made

| Decision | Reason |
|----------|--------|
| `MAX_ENTRY_YES=0.90` entry ceiling | YES >0.90 and NO where yes_price <0.10 have too little upside headroom relative to stop-loss risk — max gain ~10% vs stop at 5% |
| `STOP_LOSS_THRESHOLD=0.05` | Tightened from 10% default; limits downside on individual trades |
| $1/trade flat sizing | Data collection phase — want volume of trades, not optimal sizing |
| No re-entry guard | Removed 2026-03-21; was blocking valid repeated signals |
| No per-cycle trade cap | Removed; bot takes every HIGH/NEWS_BOOST signal it finds |
| 0.2s inter-page delay + heartbeat every 25 pages | Railway TCP idle timeout was killing scan at page ~100 |
| `Connection: keep-alive` header on scanner session | Reduces Railway TCP connection drops mid-scan |
| CoinGecko 429 → wait 60s + retry + stale cache | CoinGecko rate-limits free tier; dashboard was showing "—" for all crypto prices |
| Bot internal HTTP server port 8001 | Railway free tier has no shared filesystem between services |
| SQLite state store (`bot.db`) | API can serve last-known state immediately on cold start before cycle 1 |
| `_load_positions()` rebuilds `closed_trades` | Was always empty on startup — Trade History panel showed 0 after every restart |
| Portfolio snapshot from JSONL (not SQLite) at startup | SQLite only had last cycle's snapshot; JSONL has complete history |
| `feedparser` lazy-imported inside `_fetch_feed()` | No startup overhead if feeds unreachable |
| Gold detection negative lookahead | "Gold Card", "gold medal", "Goldman" were false-positives |
| Sports filter (NBA/NFL/UFC/MLB/etc.) | Prediction markets for games have no real edge from spot prices |
| SHORT_TERM sort-first within tier | Markets resolving ≤7 days have faster feedback loops |
| Two-speed scheduler (30 min / 5 min) | Full scan is slow (~10 min with delays); position checks need to be fast |

---

## What's Working

- Full 385-page scan completes on Railway without TCP timeout
- Signal engine: CONFLICT / NEWS_BOOST / HIGH / MEDIUM / LOW tiers all firing
- News matching from 5 RSS feeds, NEWS_BOOST elevates qualifying signals
- SHORT_TERM labeling (`⚡ SHORT` badge) for markets resolving ≤7 days
- Paper trading: every HIGH and NEWS_BOOST signal taken, $1/trade
- Auto-close: YES ≥0.95 and NO ≤0.05 resolved automatically each cycle
- Stop-loss: configurable threshold (default 10%) closes losing positions
- Dashboard: live ticker bar (BTC/ETH/SOL/XRP/HYPE/Gold/Silver), 4 panels, mobile layout
- Trade history: 44 closed trades survive Railway restarts (JSONL replay on startup)
- Telegram alerts: CONFLICT, NEWS_BOOST, HIGH signals + trade events + cycle summaries
- CoinGecko 429 backoff: waits 60s, retries once, falls back to stale cache
- Railway private networking: bot → API via `BOT_INTERNAL_URL` (no shared filesystem)

---

## Known Issues / Open Items

- **G6 — Live trading:** `src/live_trade.py` structure in place, gated by `LIVE_TRADE=true`; CLOB execution stubbed with TODO. Not ready for real money.
- **No fee model:** Polymarket fees not deducted from paper P&L. Relevant when markets < 15 min (higher fee impact). Implement before going live.
- **Yahoo Finance commodity prices** can fail outside US market hours. Set `DISABLE_YAHOO_COMMODITIES=true` if gold/silver errors appear in logs.
- **No backtesting:** Signal quality is being validated forward-only via paper trading. Vishal's RL idea (see roadmap) needs 200+ resolved trades first.
- **Win/loss data only on Railway** — local `logs/paper_trades.jsonl` is always empty since bot runs remotely. Use `GET /api/portfolio` or Railway logs for real stats.

---

## Immediate Next Steps

- Monitor Railway logs to confirm scan now completes all 385 pages (after keepalive fixes)
- Monitor CoinGecko 429 backoff in Railway API logs — look for "using cached prices" messages
- Let paper trades accumulate to ~200 resolved for meaningful win-rate data
- Watch for any remaining TCP drop issues in scanner logs

---

## Future Roadmap

**Phase 1 — Data collection (current):** Paper trade every HIGH/NEWS_BOOST at $1. Goal: 200+ resolved trades with validated signal accuracy.

**Phase 2 — Signal validation:** Review win rate by confidence tier, category, edge size. Tune signal filters. Add `SIGNAL_SIZING=confidence` ($5 HIGH, $3 MEDIUM, $2 LOW) once accuracy is confirmed.

**Phase 3 — Live trading (Tanuj's friend in India executes):** Enable `LIVE_TRADE=true` + provide API keys. CLOB execution is stubbed and ready in `src/live_trade.py`.

**Phase 4 — Fee model:** Implement Polymarket fee deduction in P&L calculations, especially relevant for 15-min markets (Tanuj's HFT bot fork).

**Phase 5 — RL on trade outcomes (Vishal's idea):** After 200+ resolved trades, train a reward model on signal features vs actual outcomes. Replace or augment confidence tiers with learned scoring.

**Oracle Cloud migration:** When Railway free tier hits $2 credit limit, migrate bot to Oracle Cloud free tier (2 OCPUs, 12 GB RAM, always-free). Docker Compose config already exists.

---

## People

| Person | Role |
|--------|------|
| **Yashdeep** | Builder, Ontario, Canada. Can view Polymarket but cannot trade (geo-restriction). Designs signal engine and bot logic. |
| **Friend in India** | Executes real trades on Polymarket on Yashdeep's behalf when live trading begins. |
| **Tanuj** | Forked repo to build a 15-min BTC/ETH HFT bot. Will need fee model implemented for short-duration markets. |
| **Vishal** | Proposed applying reinforcement learning to trade outcomes after sufficient data accumulates (target: 200+ resolved trades). |

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Bot runtime | Python 3.11, asyncio |
| HTTP client | aiohttp (async) |
| Market data | Polymarket Gamma API (gamma-api.polymarket.com) |
| Spot prices | CoinGecko free API (crypto) + Yahoo Finance undocumented chart API (gold/silver) |
| News | feedparser + 5 RSS feeds (Reuters, AP News, BBC, CoinTelegraph, Reuters Business) |
| Persistence | JSONL append log + SQLite (state_store.py) + JSON session file |
| API backend | FastAPI + uvicorn |
| Frontend | React 18 + Vite, served via nginx |
| Notifications | python-telegram-bot (async, no-op if tokens unset) |
| Logging | loguru (rotating, 10 MB / 7 days) |
| Config | python-dotenv (.env file) |
| Testing | pytest, 84 unit tests, all network mocked |
| Deployment | Railway (2 services: bot + API/frontend) |
| Container | Docker + docker-compose (local/self-hosted alternative) |
| Live trading (stub) | py-clob-client (Polymarket CLOB API) |

---

## Important Reminders for Claude

- **All `os.getenv()` calls must be inside `__init__()`**, not at module level. `load_dotenv()` runs in `bot.main()` — module-level reads silently ignore `.env`. Exception: `api.py` calls `load_dotenv()` at import.
- **`PAPER_TRADE=true` = paper trading active. `false` = observe only (no trades).** Not to be confused with live trading (separate `LIVE_TRADE` flag).
- **Railway volume** is at `/data` on the bot service only. The API service (`robust-hope`) has no volume — it reads everything via `BOT_INTERNAL_URL`.
- **`get_data_dir()`** returns `/data` if writable (Railway), else `logs/` (local). All persistent file paths must go through this.
- **Frontend dist/ is committed** — after any frontend change, run `cd frontend && npm run build` and commit the new `dist/` files.
- **Commit rules:** every commit touches `CLAUDE.md` + `README.md` + `AUDIT.md` + `CONTEXT.md` + actual code changes. No `Co-Authored-By:` lines.
- **Test suite takes ~3 minutes** due to venv import overhead. All 84 tests are unit tests with no network calls.
- **CoinGecko rate limit:** free tier gets ~10-30 req/min. Bot makes 1 batch call per cycle. Dashboard ticker makes 1 call per `/api/prices` request (cached 60s server-side).
- **Polymarket scale:** ~385 pages, ~38,572 total markets, ~20,786 with liquidity ≥ $500.
