"""
state_store.py

SQLite-backed key-value state persistence for the bot.

DB path resolution (in order):
  1. /data/bot.db  — Railway persistent volume (when mounted)
  2. logs/bot.db   — local fallback (ephemeral, survives restarts within a
                     deploy but not across Railway service rebuilds)

Keys used by the bot: "signals", "portfolio", "health"
Values are arbitrary JSON-serializable dicts.

On startup the bot reads persisted state from the DB so the internal HTTP
server can immediately serve the last known data before the first cycle
completes.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger

_CANDIDATE_PATHS = [Path("/data/bot.db"), Path("logs/bot.db")]


def _resolve_db_path() -> Path:
    for p in _CANDIDATE_PATHS:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            # Probe write access with a quick connection
            conn = sqlite3.connect(str(p))
            conn.execute("SELECT 1")
            conn.close()
            return p
        except (OSError, sqlite3.Error):
            continue
    return Path("logs/bot.db")  # last resort — mkdir may fail but we try


class StateStore:
    """
    Thin SQLite wrapper for persisting bot state snapshots.

    All methods are synchronous (sqlite3 is sync). Writes are called once
    per cycle from the bot's main async loop so blocking is negligible.
    """

    def __init__(self) -> None:
        self._path = _resolve_db_path()
        self._init()
        logger.info(f"[StateStore] Using {self._path}")

    def _init(self) -> None:
        with sqlite3.connect(str(self._path)) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    key        TEXT PRIMARY KEY,
                    value      TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def set(self, key: str, value: dict) -> None:
        """Upsert a snapshot entry. Silently ignores write errors."""
        now = datetime.now(timezone.utc).isoformat()
        try:
            with sqlite3.connect(str(self._path)) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO snapshots (key, value, updated_at) "
                    "VALUES (?, ?, ?)",
                    (key, json.dumps(value), now),
                )
                conn.commit()
        except (sqlite3.Error, TypeError) as exc:
            logger.warning(f"[StateStore] Write failed key={key!r}: {exc}")

    def get(self, key: str) -> dict | None:
        """Return stored value for key, or None if absent or unreadable."""
        try:
            with sqlite3.connect(str(self._path)) as conn:
                row = conn.execute(
                    "SELECT value FROM snapshots WHERE key = ?", (key,)
                ).fetchone()
            return json.loads(row[0]) if row else None
        except (sqlite3.Error, json.JSONDecodeError, TypeError) as exc:
            logger.warning(f"[StateStore] Read failed key={key!r}: {exc}")
            return None
