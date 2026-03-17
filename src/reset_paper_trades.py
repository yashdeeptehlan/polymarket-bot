"""
reset_paper_trades.py

One-time utility to archive and clear the paper trading state on Railway
(or locally). Moves paper_trades.jsonl to a timestamped archive file and
deletes session.json so the bot restarts with a clean $100 balance.

Usage:
    python -m src.reset_paper_trades

Safe to run while the bot is stopped. Do not run while the bot is live-writing
to paper_trades.jsonl (stop the Railway bot service first or run between cycles).
"""

import sys
from datetime import datetime, timezone
from pathlib import Path

from .paths import get_data_dir


def main() -> None:
    data_dir = get_data_dir()
    trades   = data_dir / "paper_trades.jsonl"
    session  = data_dir / "session.json"
    ts       = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    archive  = data_dir / f"paper_trades_archive_{ts}.jsonl"

    print(f"Data directory : {data_dir}")
    print()

    # 1. Archive + clear paper_trades.jsonl
    if trades.exists() and trades.stat().st_size > 0:
        trades.rename(archive)
        archive_lines = len(archive.read_text().splitlines())
        print(f"✓ Archived {archive_lines} lines → {archive.name}")
        trades.write_text("")
        print(f"✓ Created empty {trades.name}")
    elif trades.exists():
        print(f"  {trades.name} already empty — nothing to archive")
    else:
        trades.write_text("")
        print(f"✓ Created empty {trades.name}")

    # 2. Delete session.json
    if session.exists():
        session.unlink()
        print(f"✓ Deleted {session.name}")
    else:
        print(f"  {session.name} not found — nothing to delete")

    print()
    print("Reset complete. Bot will restart with $100 balance and no open positions.")


if __name__ == "__main__":
    main()
