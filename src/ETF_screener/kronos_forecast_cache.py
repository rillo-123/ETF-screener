"""Bounded local cache of the prices needed to rescore Kronos paths."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3

import numpy as np


class ForecastCache:
    def __init__(self, path: Path, limit: int = 10_000):
        self.path = path
        self.limit = limit
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS forecasts "
                "(id INTEGER PRIMARY KEY, key TEXT UNIQUE, prices BLOB NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=1)

    def get(self, key: str, paths: int) -> np.ndarray | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT prices FROM forecasts WHERE key = ?", (key,)
            ).fetchone()
        if row is None or len(row[0]) != paths * 3 * 8:
            return None
        return np.frombuffer(row[0], dtype="<f8").reshape(paths, 3)

    def put(self, key: str, prices: np.ndarray) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO forecasts (key, prices) VALUES (?, ?)",
                (key, prices.astype("<f8", copy=False).tobytes()),
            )
            db.execute(
                "DELETE FROM forecasts WHERE id <= "
                "(SELECT id FROM forecasts ORDER BY id DESC LIMIT 1 OFFSET ?)",
                (self.limit,),
            )
