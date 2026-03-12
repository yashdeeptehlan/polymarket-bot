# Polymarket Trading Bot

An async Python bot for scanning, analyzing, and (paper) trading prediction markets on [Polymarket](https://polymarket.com).

## Project Structure

```
.
├── src/
│   ├── bot.py          # Orchestrator & entry point
│   ├── scanner.py      # Market discovery & filtering
│   ├── signals.py      # Edge calculation & trade signals
│   └── paper_trade.py  # Simulated trade execution & P&L tracking
├── logs/               # Runtime logs and trade records
├── .env                # Your secrets (never commit this)
├── .env.example        # Config template
└── requirements.txt    # Python dependencies
```

## File Responsibilities

| File | Role |
|------|------|
| `src/bot.py` | Wires all components together, manages the async event loop, handles graceful shutdown |
| `src/scanner.py` | Polls the Polymarket CLOB API on a configurable interval; filters markets by liquidity and other thresholds |
| `src/signals.py` | Computes fair-value estimates, calculates edge vs. market price, emits typed `Signal` objects |
| `src/paper_trade.py` | Simulates order fills, tracks portfolio state, and logs all trades to `logs/paper_trades.jsonl` |

## Setup

```bash
# 1. Create and activate virtual environment
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment
cp .env.example .env
# Edit .env with your API keys and trading parameters

# 4. Run in paper-trade mode (default)
python -m src.bot
```

## Architecture

The bot follows a linear async pipeline each scan cycle:

```
MarketScanner.scan()
    → list of candidate markets
        → SignalEngine.evaluate_all()
            → list of Signals (edge > MIN_EDGE)
                → PaperTrader.execute()  (or live trader)
```

All components are `async`-native. The scanner drives the loop via `asyncio.sleep`, keeping CPU usage near zero between cycles.

## Configuration

All settings are controlled via `.env`. Key parameters:

| Variable | Default | Description |
|----------|---------|-------------|
| `PAPER_TRADE` | `true` | Set to `false` for live trading |
| `MAX_POSITION_SIZE` | `100` | Max USDC per trade |
| `MIN_EDGE` | `0.03` | Minimum edge (3%) required to signal |
| `SCAN_INTERVAL_SECONDS` | `60` | Seconds between market scans |
| `MIN_LIQUIDITY` | `500` | Minimum market liquidity in USDC |

## Next Steps

- [ ] Implement `MarketScanner.scan()` using `py-clob-client`
- [ ] Implement `SignalEngine.evaluate()` with your pricing model
- [ ] Implement `PaperTrader.execute()` and `close_position()`
- [ ] Add live order execution via CLOB API
- [ ] Add position monitoring and auto-close logic
