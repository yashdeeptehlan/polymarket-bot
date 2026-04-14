# Polymarket Bot — Claude Chat Context

> **Keep this file open in the first message of every new Claude conversation.**
> It is updated on every commit alongside README.md, AUDIT.md, CLAUDE.md.

---

## What This Project Is

An async Python bot that scans all ~38,000 Polymarket prediction markets every 30 minutes,
scores them by confidence (using live spot prices + RSS news), and paper-trades HIGH and
NEWS_BOOST signals at $1/trade. A React dashboard shows live signals, open positions,
trade history, and bot status. Running 24/7 on Oracle Cloud free tier (docker-compose + Caddy).
Not yet live trading — collecting data to validate the signal engine before risking real money.

---

## Current State (updated 2026-03-25)

- **Bot status:** Running on Railway, paper trading (Oracle Cloud migration code ready but deployment paused — see `oracle_migration.md`)
- **Trade size:** $1.00 per trade (flat mode, data-collection phase)
- **Active since:** Mar 16, 2026
- **Trades taken:** 268 total (15 open, 253 closed)
- **Win/loss/rate:** 36.8% (93W / 154L) — root cause diagnosed, fixes deployed Apr 14
- **Dashboard:** https://robust-hope-production-9dbe.up.railway.app
- **GitHub:** https://github.com/yashdeeptehlan/polymarket-bot
- **Test suite:** 97/97 passing

---

## Architecture

Two-speed async pipeline. Deployed as four Docker containers on Oracle Cloud free tier:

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

**Docker Compose services (Oracle Cloud):**
- `bot` — `python -m src.bot`; mounts `app_data` volume at `/data` (read-write)
- `api` — `uvicorn src.api:app`; mounts `app_data` at `/data` (read-only); reads JSONL + SQLite directly
- `frontend` — nginx serving React SPA; proxied by Caddy
- `caddy` — Caddy 2 reverse proxy; handles TLS; exposes ports 80 + 443

**No `BOT_INTERNAL_URL` needed:** bot and api share the `app_data` named volume, so api reads
`paper_trades.jsonl`, `bot.db`, `signal_history.jsonl` directly from `/data`.

**Key data files (Docker `app_data` named volume at `/data`, falls back to `logs/` locally):**
- `paper_trades.jsonl` — append-only trade log; replayed on startup to restore state
- `session.json` — daily loss limit P&L, persists across restarts
- `signal_history.jsonl` — per-cycle signal snapshots (last 1000 lines)
- `bot.db` — SQLite state store (signals/portfolio/health for fast API startup)

---

## Key Decisions Made

| Decision | Reason |
|----------|--------|
| `MAX_ENTRY_YES=0.90` entry ceiling | YES >0.90 and NO where yes_price <0.10 have too little upside headroom |
| `STOP_LOSS_THRESHOLD=0.25` | Widened from 5% after data showed 154 stop losses = -$17.33; 94% win rate when held to resolution |
| `BLOCKED_CATEGORIES=POLITICS,OTHER` | No spot-price edge on these markets; POLITICS 17% win rate, OTHER 29% |
| NEWS_BOOST requires `price_vs_target is not None` | Prevented unvalidated geopolitical signals from being boosted into trades |
| $1/trade flat sizing | Data collection phase — want volume of trades, not optimal sizing |
| No re-entry guard | Removed 2026-03-21; was blocking valid repeated signals |
| No per-cycle trade cap | Removed; bot takes every HIGH/NEWS_BOOST signal it finds |
| 0.2s inter-page delay + heartbeat every 25 pages | TCP idle timeout was killing scan at page ~100 |
| `Connection: keep-alive` header on scanner session | Reduces TCP connection drops mid-scan |
| CoinGecko 429 → wait 60s + retry + stale cache | CoinGecko rate-limits free tier; dashboard was showing "—" for all crypto prices |
| Shared `app_data` Docker volume (not BOT_INTERNAL_URL) | Oracle Cloud single VM — api reads files directly, no network hop needed |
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

- Full 385-page scan completes without TCP timeout
- Signal engine: CONFLICT / NEWS_BOOST / HIGH / MEDIUM / LOW tiers all firing
- News matching from 5 RSS feeds, NEWS_BOOST elevates qualifying signals
- SHORT_TERM labeling (`⚡ SHORT` badge) for markets resolving ≤7 days
- EV filter: blocks unvalidated YES (no spot price), CRYPTO YES, and marginal high-priced NO
- Entry ceiling: `MAX_ENTRY_YES=0.90` blocks YES >0.90 and NO where yes_price <0.10
- Paper trading: every HIGH and NEWS_BOOST signal taken, $1/trade
- Auto-close: YES ≥0.95 and NO ≤0.05 resolved automatically each cycle
- Stop-loss: 5% threshold (`STOP_LOSS_THRESHOLD=0.05`)
- Dashboard: live ticker bar (BTC/ETH/SOL/XRP/HYPE/Gold/Silver), 4 panels, mobile layout
- Trade history: closed trades survive restarts (JSONL replay on startup)
- Telegram alerts: CONFLICT, NEWS_BOOST, HIGH signals + trade events + cycle summaries
- CoinGecko 429 backoff: waits 60s, retries once, falls back to stale cache
- Docker Compose on Oracle Cloud: shared `app_data` volume replaces Railway private networking

---

## Known Issues / Open Items

- **G6 — Live trading:** `src/live_trade.py` structure in place, gated by `LIVE_TRADE=true`; CLOB execution stubbed with TODO. Not ready for real money.
- **No fee model:** Polymarket fees not deducted from paper P&L. Relevant when markets < 15 min (higher fee impact). Implement before going live.
- **Yahoo Finance commodity prices** can fail outside US market hours. Set `DISABLE_YAHOO_COMMODITIES=true` if gold/silver errors appear in logs.
- **No backtesting:** Signal quality is being validated forward-only via paper trading. Vishal's RL idea (see roadmap) needs 200+ resolved trades first.
- **Win/loss data only on Oracle server** — local `logs/paper_trades.jsonl` is empty since bot runs remotely. Use `GET /api/portfolio` or `docker compose exec bot python -m src.backcheck` for real stats.

---

## Immediate Next Steps

- **Deploy the three signal fixes to Railway** — set `STOP_LOSS_THRESHOLD=0.25` and `BLOCKED_CATEGORIES=POLITICS,OTHER` in Railway dashboard variables; push latest code
- Let trades accumulate under new rules; target 100+ resolved with new filters to validate improvement
- Oracle Cloud migration: on hold; all code committed; see `oracle_migration.md` for step-by-step when account is ready

---

## Future Roadmap

**Phase 1 — Data collection (current):** Paper trade every HIGH/NEWS_BOOST at $1. Goal: 200+ resolved trades with validated signal accuracy.

**Phase 2 — Signal validation:** Review win rate by confidence tier, category, edge size. Tune signal filters. Add `SIGNAL_SIZING=confidence` ($5 HIGH, $3 MEDIUM, $2 LOW) once accuracy is confirmed.

**Phase 3 — Live trading (Tanuj's friend in India executes):** Enable `LIVE_TRADE=true` + provide API keys. CLOB execution is stubbed and ready in `src/live_trade.py`.

**Phase 4 — Fee model:** Implement Polymarket fee deduction in P&L calculations, especially relevant for 15-min markets (Tanuj's HFT bot fork).

**Phase 5 — RL on trade outcomes (Vishal's idea):** After 200+ resolved trades, train a reward model on signal features vs actual outcomes. Replace or augment confidence tiers with learned scoring.

**Oracle Cloud (current):** Migrated from Railway. Single VM (2 OCPUs, 12 GB RAM, always-free). Four Docker containers: bot + api + frontend + Caddy. Shared `app_data` named volume. Auto-HTTPS via Caddy once a domain is pointed at the server.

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
| Testing | pytest, 91 unit tests, all network mocked |
| Deployment | Oracle Cloud free tier (2 OCPUs, 12 GB RAM), docker-compose, 4 containers |
| Reverse proxy | Caddy 2 (auto-HTTPS via Let's Encrypt when domain is set) |
| Container | Docker + docker-compose |
| Live trading (stub) | py-clob-client (Polymarket CLOB API) |

---

## Important Reminders for Claude

- **All `os.getenv()` calls must be inside `__init__()`**, not at module level. `load_dotenv()` runs in `bot.main()` — module-level reads silently ignore `.env`. Exception: `api.py` calls `load_dotenv()` at import.
- **`PAPER_TRADE=true` = paper trading active. `false` = observe only (no trades).** Not to be confused with live trading (separate `LIVE_TRADE` flag).
- **Docker volume:** `app_data` named volume mounted at `/data` in both `bot` (rw) and `api` (ro). `get_data_dir()` returns `/data` when it exists and is writable, else `logs/` for local dev.
- **No BOT_INTERNAL_URL on Oracle:** api reads files directly from the shared volume. `BOT_INTERNAL_URL` only needed if running bot and api on separate machines/VMs with no shared volume.
- **Caddy HTTPS:** to enable, replace `:80` in `Caddyfile` with your domain. Caddy auto-provisions Let's Encrypt cert. Run `docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`.
- **Frontend dist/ is committed** — after any frontend change, run `cd frontend && npm run build` and commit the new `dist/` files.
- **Commit rules:** every commit touches `CLAUDE.md` + `README.md` + `AUDIT.md` + `CONTEXT.md` + actual code changes. No `Co-Authored-By:` lines.
- **Test suite ~3 min** due to venv import overhead. 91 unit tests, no network calls.
- **CoinGecko rate limit:** free tier gets ~10-30 req/min. Bot makes 1 batch call per cycle. Dashboard ticker makes 1 call per `/api/prices` request (cached 60s server-side).
- **Polymarket scale:** ~385 pages, ~38,572 total markets, ~20,786 with liquidity ≥ $500.
