import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from app.models import Command, STATE_OK, Telemetry

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS telemetry(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,
  node_id TEXT NOT NULL,
  reading_id INTEGER,
  temperature REAL,
  humidity REAL,
  applied_value INTEGER,
  state TEXT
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
  last_reading_id INTEGER,
  lost_total INTEGER DEFAULT 0,
  node_state TEXT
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
  ttl_s INTEGER DEFAULT 6,
  source TEXT,
  result TEXT,
  applied_value INTEGER,
  node_state TEXT,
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
            self._migrate_schema()
            self._conn.commit()
            row = self._conn.execute(
                "SELECT COALESCE(MAX(cmd_id), 0) AS max_id FROM commands"
            ).fetchone()
            db_max = int(row["max_id"]) if row else 0
            # Khởi tạo bằng epoch giây (mqtt_contract v0.3 mục 6), đồng thời tránh đụng PK SQLite
            self._last_cmd_id = max(int(time.time()), db_max)

    def _table_columns(self, table: str) -> set[str]:
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {str(r["name"]) for r in rows}

    def _ensure_column(self, table: str, col: str, col_def: str) -> None:
        if col not in self._table_columns(table):
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")

    def _migrate_schema(self) -> None:
        """Nâng cấp mượt schema cũ (seq/status) sang contract v0.3 nếu mở DB đã có."""
        tel_cols = self._table_columns("telemetry")
        if "reading_id" not in tel_cols:
            self._conn.execute("ALTER TABLE telemetry ADD COLUMN reading_id INTEGER")
            if "seq" in tel_cols:
                self._conn.execute(
                    "UPDATE telemetry SET reading_id = seq WHERE reading_id IS NULL"
                )
        self._ensure_column("telemetry", "applied_value", "INTEGER")
        self._ensure_column("telemetry", "state", "TEXT")

        dev_cols = self._table_columns("devices")
        if "last_reading_id" not in dev_cols:
            self._conn.execute("ALTER TABLE devices ADD COLUMN last_reading_id INTEGER")
            if "last_seq" in dev_cols:
                self._conn.execute(
                    "UPDATE devices SET last_reading_id = last_seq WHERE last_reading_id IS NULL"
                )
        self._ensure_column("devices", "node_state", "TEXT")

        self._ensure_column("commands", "ttl_s", "INTEGER DEFAULT 6")
        self._ensure_column("commands", "result", "TEXT")
        self._ensure_column("commands", "applied_value", "INTEGER")
        self._ensure_column("commands", "node_state", "TEXT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- Telemetry ---

    def save_telemetry(self, tel: Telemetry) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO telemetry(
                  ts, node_id, reading_id, temperature, humidity, applied_value, state
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tel.ts,
                    tel.node_id,
                    tel.reading_id,
                    tel.temperature,
                    tel.humidity,
                    tel.applied_value,
                    tel.state,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_after(self, last_id: int, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, ts, node_id, reading_id, temperature, humidity, applied_value, state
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
                SELECT id, ts, node_id, reading_id, temperature, humidity, applied_value, state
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
        last_reading_id: int | None = None,
        lost_delta: int = 0,
        node_state: str | None = None,
    ) -> None:
        with self._lock:
            existing = self.get_device(node_id)
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO devices(
                      node_id, online, last_seen, last_reading_id, lost_total, node_state
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        node_id,
                        int(online),
                        last_seen,
                        last_reading_id,
                        max(0, lost_delta),
                        node_state,
                    ),
                )
            else:
                new_last_seen = last_seen if last_seen is not None else existing["last_seen"]
                new_last_rid = (
                    last_reading_id
                    if last_reading_id is not None
                    else existing["last_reading_id"]
                )
                new_lost = int(existing["lost_total"] or 0) + max(0, lost_delta)
                new_state = node_state if node_state is not None else existing["node_state"]
                self._conn.execute(
                    """
                    UPDATE devices
                    SET online = ?, last_seen = ?, last_reading_id = ?, lost_total = ?, node_state = ?
                    WHERE node_id = ?
                    """,
                    (int(online), new_last_seen, new_last_rid, new_lost, new_state, node_id),
                )
            self._conn.commit()

    def get_device(self, node_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT node_id, online, last_seen, last_reading_id, lost_total, node_state
                FROM devices
                WHERE node_id = ?
                """,
                (node_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT node_id, online, last_seen, last_reading_id, lost_total, node_state
                FROM devices
                ORDER BY node_id
                """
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
                (node_id, target, int(value), ts),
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
        result: str,
        retries: int,
        applied_value: int | None = None,
        node_state: str | None = None,
        created_at: int | None = None,
        acked_at: int | None = None,
    ) -> None:
        now = _now_ms()
        c_at = created_at if created_at is not None else now
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO commands(
                  cmd_id, node_id, target, value, ttl_s, source, result,
                  applied_value, node_state, retries, created_at, acked_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cmd_id) DO UPDATE SET
                  result = excluded.result,
                  applied_value = excluded.applied_value,
                  node_state = excluded.node_state,
                  retries = excluded.retries,
                  acked_at = excluded.acked_at
                """,
                (
                    cmd.cmd_id,
                    cmd.node_id,
                    cmd.target,
                    cmd.value,
                    cmd.ttl_s,
                    cmd.source,
                    result,
                    applied_value,
                    node_state,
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
                SELECT cmd_id, node_id, target, value, ttl_s, source, result,
                       applied_value, node_state, retries, created_at, acked_at
                FROM commands
                ORDER BY cmd_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                if d.get("result") is None:
                    d["result"] = STATE_OK
                out.append(d)
            return out
