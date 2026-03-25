"""
paths.py

Resolves the persistent data directory at runtime:

  /data/   — Docker named volume mount (Oracle Cloud, docker-compose)
  logs/    — local dev fallback (created if absent)

Import get_data_dir() anywhere a persistent file path is needed so that
all state files (paper_trades.jsonl, session.json, signal_history.jsonl,
bot.db, portfolio_report.txt) land in the same volume across restarts.

In docker-compose.yml the `app_data` named volume is mounted at /data in
both the bot (rw) and api (ro) containers, so both services resolve the
same files without any network hop.
"""

import os
from pathlib import Path


def get_data_dir() -> Path:
    """
    Returns /data if it exists and is writable (Docker volume mount),
    otherwise falls back to logs/ in the working directory (local dev).

    The check is: directory exists AND is writable.
    - Docker (Oracle / any compose deployment): /data volume → /data
    - Local dev without /data: creates and returns logs/
    """
    data_dir = Path("/data")
    if data_dir.exists() and os.access(data_dir, os.W_OK):
        return data_dir
    logs_dir = Path("logs")
    logs_dir.mkdir(exist_ok=True)
    return logs_dir
