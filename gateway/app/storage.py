import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from app.models import Command, Telemetry

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS telemetry(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,
  node_id TEXT NOT NULL,
  seq INTEGER,
  temperature REAL,
  humidity REAL
);
CREATE INDEX IF NOT EXISTS idx_tel_node_ts ON telemetry(node_id, ts);

CREATE TABLE IF NOT EXISTS sync_cursor(
  target TEXT PRIMARY KEY,
  last_id INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS devices(
  node_id TEXT PRIMARY KEY,
  online INTEGER DEFAULT 0,
  last_seen INTEGER,
  last_seq INTEGER,
  lost_total INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS device_state(
  node_id TEXT,
  target INTEGER,
  value INTEGER,
  updated_at INTEGER,
  PRIMARY KEY(node_id, target)
);

CREATE TABLE IF NOT EXISTS config(
  key TEXT PRIMARY KEY,
  value TEXT,
  updated_at INTEGER,
  source TEXT
);

CREATE TABLE IF NOT EXISTS commands(
  cmd_id INTEGER PRIMARY KEY,
  node_id TEXT,
  target INTEGER,
  value INTEGER,
  source TEXT,
  status INTEGER,
  retries INTEGER DEFAULT 0,
  created_at INTEGER,
  acked_at INTEGER
);
"""


def _now_ms() -> int:
    return int(time.time() * 1000)


class Storage:
    def __init__(self, db_path: str = "data/gateway.db") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()
            row = self._conn.execute(
                "SELECT COALESCE(MAX(cmd_id), 0) AS max_id FROM commands"
            ).fetchone()
            self._last_cmd_id = int(row["max_id"]) if row else 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- Telemetry ---

    def save_telemetry(self, tel: Telemetry) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO telemetry(ts, node_id, seq, temperature, humidity)
                VALUES (?, ?, ?, ?, ?)
                """,
                (tel.ts, tel.node_id, tel.seq, tel.temperature, tel.humidity),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_after(self, last_id: int, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, ts, node_id, seq, temperature, humidity
                FROM telemetry
                WHERE id > ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (last_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def max_telemetry_id(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(id), 0) AS max_id FROM telemetry"
            ).fetchone()
            return int(row["max_id"]) if row else 0

    def get_latest_telemetry(self, node_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT id, ts, node_id, seq, temperature, humidity
                FROM telemetry
                WHERE node_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (node_id,),
            ).fetchone()
            return dict(row) if row else None

    def prune_synced_telemetry(self, retention_days: int, targets: list[str]) -> int:
        if retention_days <= 0 or not targets:
            return 0
        cutoff_ms = _now_ms() - retention_days * 86400 * 1000
        with self._lock:
            cursors = [self.get_cursor(t) for t in targets]
            min_synced_id = min(cursors)
            if min_synced_id <= 0:
                return 0
            cur = self._conn.execute(
                "DELETE FROM telemetry WHERE id <= ? AND ts < ?",
                (min_synced_id, cutoff_ms),
            )
            self._conn.commit()
            return int(cur.rowcount)

    # --- Sync cursor ---

    def ensure_cursor(self, target: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO sync_cursor(target, last_id) VALUES (?, 0)",
                (target,),
            )
            self._conn.commit()

    def get_cursor(self, target: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT last_id FROM sync_cursor WHERE target = ?",
                (target,),
            ).fetchone()
            return int(row["last_id"]) if row else 0

    def set_cursor(self, target: str, last_id: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sync_cursor(target, last_id) VALUES (?, ?)
                ON CONFLICT(target) DO UPDATE SET last_id = excluded.last_id
                """,
                (target, last_id),
            )
            self._conn.commit()

    def get_queue_size(self, target: str) -> int:
        with self._lock:
            return max(0, self.max_telemetry_id() - self.get_cursor(target))

    # --- Devices ---

    def upsert_device(
        self,
        node_id: str,
        online: int,
        last_seen: int | None = None,
        last_seq: int | None = None,
        lost_delta: int = 0,
    ) -> None:
        with self._lock:
            existing = self.get_device(node_id)
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO devices(node_id, online, last_seen, last_seq, lost_total)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (node_id, int(online), last_seen, last_seq, max(0, lost_delta)),
                )
            else:
                new_last_seen = last_seen if last_seen is not None else existing["last_seen"]
                new_last_seq = last_seq if last_seq is not None else existing["last_seq"]
                new_lost = int(existing["lost_total"] or 0) + max(0, lost_delta)
                self._conn.execute(
                    """
                    UPDATE devices
                    SET online = ?, last_seen = ?, last_seq = ?, lost_total = ?
                    WHERE node_id = ?
                    """,
                    (int(online), new_last_seen, new_last_seq, new_lost, node_id),
                )
            self._conn.commit()

    def get_device(self, node_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT node_id, online, last_seen, last_seq, lost_total FROM devices WHERE node_id = ?",
                (node_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT node_id, online, last_seen, last_seq, lost_total FROM devices ORDER BY node_id"
            ).fetchall()
            return [dict(r) for r in rows]

    def count_online_nodes(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM devices WHERE online = 1"
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def delete_device(self, node_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM device_state WHERE node_id = ?", (node_id,))
            self._conn.execute("DELETE FROM devices WHERE node_id = ?", (node_id,))
            self._conn.commit()

    # --- Device actuator state ---

    def set_state(
        self,
        node_id: str,
        target: int,
        value: int,
        updated_at: int | None = None,
    ) -> None:
        ts = updated_at if updated_at is not None else _now_ms()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO device_state(node_id, target, value, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(node_id, target) DO UPDATE SET
                  value = excluded.value,
                  updated_at = excluded.updated_at
                """,
                (node_id, target, value, ts),
            )
            self._conn.commit()

    def get_state(self, node_id: str, target: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT node_id, target, value, updated_at
                FROM device_state
                WHERE node_id = ? AND target = ?
                """,
                (node_id, target),
            ).fetchone()
            return dict(row) if row else None

    def get_node_states(self, node_id: str) -> dict[int, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT target, value, updated_at
                FROM device_state
                WHERE node_id = ?
                ORDER BY target ASC
                """,
                (node_id,),
            ).fetchall()
            return {
                int(r["target"]): {"value": int(r["value"]), "updated_at": r["updated_at"]}
                for r in rows
            }

    # --- Config ---

    def get_config(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM config WHERE key = ?",
                (key,),
            ).fetchone()
            return str(row["value"]) if row else None

    def set_config(
        self,
        key: str,
        value: Any,
        source: str,
        updated_at: int | None = None,
    ) -> None:
        ts = updated_at if updated_at is not None else _now_ms()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO config(key, value, updated_at, source)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                  value = excluded.value,
                  updated_at = excluded.updated_at,
                  source = excluded.source
                """,
                (key, str(value), ts, source),
            )
            self._conn.commit()

    def get_cfg(self, node_id: str, key: str, defaults: dict[str, Any]) -> Any:
        """Tra `node_id:key` trong DB trước, không có thì rơi về `defaults`."""
        raw = self.get_config(f"{node_id}:{key}")
        if raw is None:
            raw = self.get_config(key)
        default_val = defaults.get(key)
        if raw is None:
            return default_val
        if isinstance(default_val, bool):
            return raw.lower() in ("1", "true", "yes")
        if isinstance(default_val, int):
            try:
                return int(float(raw))
            except ValueError:
                return default_val
        if isinstance(default_val, float):
            try:
                return float(raw)
            except ValueError:
                return default_val
        return raw

    # --- Commands ---

    def next_cmd_id(self) -> int:
        with self._lock:
            self._last_cmd_id += 1
            return self._last_cmd_id

    def log_command(
        self,
        cmd: Command,
        status: int,
        retries: int,
        created_at: int | None = None,
        acked_at: int | None = None,
    ) -> None:
        now = _now_ms()
        c_at = created_at if created_at is not None else now
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO commands(
                  cmd_id, node_id, target, value, source, status, retries, created_at, acked_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cmd_id) DO UPDATE SET
                  status = excluded.status,
                  retries = excluded.retries,
                  acked_at = excluded.acked_at
                """,
                (
                    cmd.cmd_id,
                    cmd.node_id,
                    cmd.target,
                    cmd.value,
                    cmd.source,
                    status,
                    retries,
                    c_at,
                    acked_at,
                ),
            )
            self._conn.commit()

    def get_recent_commands(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT cmd_id, node_id, target, value, source, status, retries, created_at, acked_at
                FROM commands
                ORDER BY cmd_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
