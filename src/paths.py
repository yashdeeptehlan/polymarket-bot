"""
paths.py

Resolves the persistent data directory at runtime:

  /data/   — when a Railway volume is mounted (exists + writable)
  logs/    — local dev fallback (created if absent)

Import get_data_dir() anywhere a persistent file path is needed so that
all state files (paper_trades.jsonl, session.json, signal_history.jsonl,
bot.db, portfolio_report.txt) land in the same volume on Railway instead
of the ephemeral container filesystem.
"""

import os
from pathlib import Path


def get_data_dir() -> Path:
    """
    Returns /data if a Railway persistent volume is mounted there,
    otherwise falls back to logs/ in the working directory.

    The check is: directory exists AND is writable.  This means:
    - Local dev without /data: uses logs/ as before.
    - Railway with volume at /data: uses /data.
    - Railway without volume: /data doesn't exist → uses logs/.
    """
    data_dir = Path("/data")
    if data_dir.exists() and os.access(data_dir, os.W_OK):
        return data_dir
    logs_dir = Path("logs")
    logs_dir.mkdir(exist_ok=True)
    return logs_dir
