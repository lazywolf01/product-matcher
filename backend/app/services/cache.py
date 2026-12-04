import json
import sqlite3
import time
from pathlib import Path
from typing import Optional


class ResponseCache:
    """Simple SQLite key-value cache with TTL for product matches and page scrapes."""

    def __init__(self, db_path: str, ttl_seconds: int = 3600) -> None:
        self.db_path = Path(db_path)
        self.ttl_seconds = ttl_seconds
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10.0)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kv_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, key: str) -> Optional[dict]:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload, expires_at FROM kv_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            payload, expires_at = row
            if expires_at < now:
                conn.execute("DELETE FROM kv_cache WHERE cache_key = ?", (key,))
                conn.commit()
                return None
            return json.loads(payload)

    def set(self, key: str, value: dict, ttl_seconds: Optional[int] = None) -> None:
        ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        expires_at = time.time() + ttl
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_cache (cache_key, payload, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload = excluded.payload,
                    expires_at = excluded.expires_at
                """,
                (key, json.dumps(value), expires_at),
            )
            conn.commit()

    def clear_expired(self) -> int:
        now = time.time()
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM kv_cache WHERE expires_at < ?", (now,))
            conn.commit()
            return cursor.rowcount
