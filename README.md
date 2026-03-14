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
│   └── backcheck.py     # Portfolio review tool: P&L by position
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

3. SignalEngine.evaluate_all()
   └─ Filter: time window (3–30d), liquidity (>$5k), price bounds (0.05–0.95), no sports
   └─ Enrich: fetch live spot prices, compute confidence (CONFLICT/HIGH/MEDIUM/LOW)
   └─ Sort: CONFLICT → HIGH → MEDIUM → LOW, then by edge

4. PaperTrader.execute() — HIGH confidence only, max 3 per cycle
```

## Confidence Tiers

| Tier | Meaning |
|------|---------|
| `CONFLICT` | Signal contradicts where spot price currently sits — potential mispricing |
| `HIGH` | Signal confirmed, spot > 15% away from target |
| `MEDIUM` | Signal confirmed, spot 5–15% from target |
| `LOW` | Signal confirmed but target very close to spot (< 5%) |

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
| `SIGNAL_SIZE` | `5.0` | USDC per paper trade |
| `SCANNER_MIN_DAYS_OUT` | `5` | Scanner excludes markets resolving sooner |
| `MIN_LIQUIDITY` | `500` | Scanner minimum liquidity filter |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

## P&L Mechanics

- **Shares-based**: buying YES at price `p` with `s` USDC gives `s/p` shares
- **Profit**: `(exit_price - entry_price) × shares`
- **Balance**: restored correctly across restarts by replaying full trade log
- **Session P&L**: persists to `logs/session.json`, keyed by date — daily loss limit survives restarts
- **Daily loss limit**: `$-10` — halts trading for the day if breached

## Audit Status

See [AUDIT.md](AUDIT.md) for current health status and open issues.
