"""持久化缓存（SQLite）：跨进程重启保持评估结果与多模态推理缓存一致性（F9）。

仅依赖 Python 标准库 sqlite3，使用线程安全锁与 WAL 模式，支持高并发读写。
"""

from contextvars import ContextVar
import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional


# A fresh evaluation shares visual inference only among workers in the same request.
fresh_results = ContextVar("fresh_results", default=None)


class PersistentCache:
    """基于 SQLite 的键值 JSON 持久化缓存，按 namespace 隔离（如 capability / vlm）。"""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        if not self._initialized:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kv_cache (
                    namespace TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    payload   TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (namespace, cache_key)
                )
                """
            )
            conn.commit()
            self._initialized = True
        return conn

    def get(self, namespace: str, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not self.db_path.exists() and not self._initialized:
                return None
            try:
                conn = self._connect()
                try:
                    row = conn.execute(
                        "SELECT payload FROM kv_cache WHERE namespace = ? AND cache_key = ?",
                        (namespace, key),
                    ).fetchone()
                finally:
                    conn.close()
                if row is None:
                    return None
                return json.loads(row[0])
            except Exception:
                return None

    def set(self, namespace: str, key: str, value: Dict[str, Any]) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            try:
                conn = self._connect()
                try:
                    conn.execute(
                        """
                        INSERT INTO kv_cache (namespace, cache_key, payload, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(namespace, cache_key)
                        DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at
                        """,
                        (namespace, key, payload, now),
                    )
                    conn.commit()
                finally:
                    conn.close()
            except Exception:
                pass

    def clear(self, namespace: Optional[str] = None) -> None:
        with self._lock:
            if not self.db_path.exists():
                return
            try:
                conn = self._connect()
                try:
                    if namespace:
                        conn.execute("DELETE FROM kv_cache WHERE namespace = ?", (namespace,))
                    else:
                        conn.execute("DELETE FROM kv_cache")
                    conn.commit()
                finally:
                    conn.close()
            except Exception:
                pass
