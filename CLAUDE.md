# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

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
```

Note: pytest runs take ~2–3 minutes due to import overhead from the large venv (aiohttp, tenacity, etc.). All tests are unit tests — no network calls.

## Architecture

The bot is a single async pipeline that runs on a configurable interval:

```
_close_resolved_positions()   ← auto-closes positions at threshold prices
    ↓
MarketScanner.scan()          ← paginates Gamma API, deduplicates, filters
    ↓
SignalEngine.evaluate_all()   ← filters, enriches with spot prices, ranks
    ↓
PaperTrader.execute()         ← flat $5 paper trades, HIGH confidence only
```

**Critical constraint:** All `os.getenv()` calls that should be configurable via `.env` must live inside `__init__()` methods, not at module level. `load_dotenv()` runs in `bot.main()` — any module-level `os.getenv()` call executes before `.env` is loaded and silently ignores overrides.

### Data flow between modules

- `scanner.py` → produces `list[dict]` with keys: `market_id`, `question`, `yes_price`, `no_price`, `volume`, `liquidity`, `end_date`
- `signals.py` consumes that list, produces `list[Signal]` dataclasses
- `paper_trade.py` consumes `Signal` objects, persists to `logs/paper_trades.jsonl` (JSONL, append-only, `event=open|close`)
- `bot.py` owns the scheduler loop and wires everything together

### Signal confidence pipeline

`SignalEngine.evaluate_all()` runs in three passes:
1. **Filter** — time window (3–30d), liquidity (>$5k), price bounds (0.05–0.95), sports exclusion
2. **Enrich** — `pricer.fetch_spot_prices()` fetches live spot; `_compute_confidence()` compares spot to question's dollar target → `CONFLICT | HIGH | MEDIUM | LOW`
3. **EV filter** — NO positions priced ≥0.85 require `HIGH` confidence AND spot >25% from target

Sort order: `CONFLICT → HIGH → MEDIUM → LOW`, then by edge within tier.

### Price enrichment details

`_detect_asset()` matches question text → asset name → `pricer.py` fetcher:
- Crypto: CoinGecko batch API (one HTTP call for all needed coins)
- Gold/Silver: Yahoo Finance `GC=F` / `SI=F` futures (undocumented endpoint, can break)
- `crude_oil`: always returns `None` (no free unauthenticated source)

Gold asset pattern excludes "Gold Card/Cards" and "gold medal" via negative lookahead. `(HIGH)` and `(LOW)` in question titles are parsed as direction markers by `_UPWARD_RE` / `_DOWNWARD_RE`.

### State persistence

| File | Purpose |
|------|---------|
| `logs/paper_trades.jsonl` | Append-only trade log; replayed on startup to restore balance and open positions |
| `logs/session.json` | `{"date": "YYYY-MM-DD", "session_pnl": float}` — daily loss limit persists across restarts |
| `logs/signal_history.jsonl` | Per-cycle signal snapshots; no rotation, grows unboundedly |
| `logs/bot.log` | Rotating log (10 MB, 7 days) |

`PaperTrader._load_positions()` replays the full JSONL from the beginning each startup to compute correct balance: opens subtract, closes add back stake+pnl.

### PAPER_TRADE mode flag

`PAPER_TRADE=true` (default) → paper trading active
`PAPER_TRADE=false` → observe-only (signals logged, no trades placed)
There is no live trading implementation.

## Test suite

`tests/` contains 74 unit tests covering the 9 critical bugs fixed 2026-03-14:

| File | Tests | Covers |
|------|-------|--------|
| `tests/test_signals.py` | 53 | PAPER_TRADE flag, (HIGH)/(LOW) parsing, gold false-positives, sports filter, EV filter, sort order |
| `tests/test_scanner.py` | 21 | Deduplication, balance restoration from JSONL, session P&L persistence |

All tests mock network calls. Run with `pytest tests/ -v`.

## Known open issues

See `AUDIT.md` for the full prioritized issue list. Key YELLOW items affecting daily work:
- Position sizing is flat $5 regardless of confidence or edge
- Yahoo Finance spot prices for gold/silver can break silently outside market hours
- `signal_history.jsonl` has no rotation — prune manually if it grows large
- `py-clob-client`, `web3`, `pandas`, `numpy` in `requirements.txt` are unused dead dependencies

## Commit rules

- Omit `Co-Authored-By:` lines from all commits
- After every commit, update `README.md` and `AUDIT.md` (append to audit log with fixed/open items and current health score RED/YELLOW/GREEN)
- After every commit, update `CLAUDE.md` as well. Specifically:
  - **Commands** — add any new scripts or entry points
  - **Architecture** — reflect any data flow or module-boundary changes
  - **Known open issues** — keep in sync with `AUDIT.md` YELLOW items that affect daily work
  - **Any new patterns or constraints** discovered during the work (e.g. API quirks, ordering requirements)
- Every commit therefore touches at minimum: `CLAUDE.md`, `README.md`, `AUDIT.md`, plus the actual code changes
