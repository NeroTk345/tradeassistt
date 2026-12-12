"""Persist AI research notes in the same SQLite file (table ``research_notes``)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

_DDL = """CREATE TABLE IF NOT EXISTS research_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticker TEXT NOT NULL,
  mode TEXT NOT NULL,
  note_json TEXT NOT NULL,
  created_at TEXT NOT NULL
)"""


class ResearchStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._mem = sqlite3.connect(":memory:") if self.db_path == ":memory:" else None
        with self._c() as c:
            c.execute(_DDL)

    def _c(self) -> sqlite3.Connection:
        return self._mem or sqlite3.connect(self.db_path)

    def save(self, note: dict) -> int:
        conn = self._c()
        with conn:
            cur = conn.execute(
                "INSERT INTO research_notes (ticker, mode, note_json, created_at) VALUES (?, ?, ?, ?)",
                (note["ticker"].upper(), note.get("mode", "unknown"), json.dumps(note),
                 datetime.now(timezone.utc).isoformat(timespec="seconds")))
        rid = cur.lastrowid
        if self._mem is None:
            conn.close()
        return rid

    def latest(self, ticker: str) -> dict | None:
        conn = self._c()
        row = conn.execute("SELECT note_json, created_at FROM research_notes WHERE ticker = ? "
                           "ORDER BY id DESC LIMIT 1", (ticker.upper(),)).fetchone()
        if self._mem is None:
            conn.close()
        if row is None:
            return None
        return json.loads(row[0]) | {"created_at": row[1]}
