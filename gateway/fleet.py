"""Central fleet registry for authenticated MCP node heartbeats.

The fleet database is separate from per-node audit databases. Node credentials
are loaded from a Docker secret file when configured, with env JSON retained
only as a backwards-compatible development fallback.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = os.environ.get("FLEET_DB_PATH", "/data/audit/fleet.db")
NODE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def valid_node_id(value: Any) -> bool:
    return isinstance(value, str) and bool(NODE_ID_RE.fullmatch(value))


def load_node_tokens() -> dict[str, str]:
    """Read central node secrets from a mounted secret file or dev env JSON."""
    secret_path = os.environ.get("FLEET_NODE_TOKENS_FILE", "").strip()
    if secret_path:
        try:
            raw = Path(secret_path).read_text(encoding="utf-8")
        except OSError:
            return {}
    else:
        raw = os.environ.get("FLEET_NODE_TOKENS", "{}")
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        node_id: secret
        for node_id, secret in parsed.items()
        if valid_node_id(node_id) and isinstance(secret, str) and len(secret) >= 32
    }


def get_node_secret(node_id: str) -> str | None:
    return load_node_tokens().get(node_id)


class FleetStore:
    """Thread-safe SQLite registry with bounded heartbeat history."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH) -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS fleet_nodes (
                        node_id TEXT PRIMARY KEY,
                        node_name TEXT NOT NULL,
                        hostname TEXT NOT NULL,
                        version TEXT NOT NULL,
                        first_seen TEXT NOT NULL,
                        last_seen TEXT NOT NULL,
                        last_seen_epoch REAL NOT NULL,
                        last_sent_at INTEGER NOT NULL,
                        remote_ip TEXT NOT NULL DEFAULT '',
                        services_json TEXT NOT NULL,
                        metrics_json TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS fleet_heartbeats (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        node_id TEXT NOT NULL,
                        received_at TEXT NOT NULL,
                        received_epoch REAL NOT NULL,
                        sent_at INTEGER NOT NULL,
                        metrics_json TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS ix_fleet_heartbeats_node_time
                        ON fleet_heartbeats(node_id, received_epoch DESC);
                    """
                )
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _json_object(value: Any, limit: int = 48_000) -> str:
        if not isinstance(value, dict):
            value = {}
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > limit:
            raise ValueError("heartbeat object exceeds size limit")
        return encoded

    def upsert_heartbeat(self, payload: dict[str, Any]) -> bool:
        node_id = payload.get("node_id")
        if not valid_node_id(node_id):
            raise ValueError("invalid node_id")
        sent_at = payload.get("sent_at")
        if isinstance(sent_at, bool) or not isinstance(sent_at, int) or sent_at <= 0:
            raise ValueError("invalid sent_at")

        node_name = str(payload.get("node_name") or node_id)[:120]
        hostname = str(payload.get("hostname") or "unknown")[:255]
        version = str(payload.get("version") or "unknown")[:120]
        services_json = self._json_object(payload.get("services"))
        metrics_json = self._json_object(payload.get("metrics"))
        now_epoch = time.time()
        now_text = _utcnow()

        with self._lock:
            conn = self._connect()
            try:
                previous = conn.execute(
                    "SELECT last_sent_at FROM fleet_nodes WHERE node_id=?", (node_id,)
                ).fetchone()
                if previous and sent_at <= int(previous["last_sent_at"]):
                    return False
                conn.execute(
                    """
                    INSERT INTO fleet_nodes (
                        node_id, node_name, hostname, version, first_seen, last_seen,
                        last_seen_epoch, last_sent_at, remote_ip, services_json, metrics_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        node_name=excluded.node_name,
                        hostname=excluded.hostname,
                        version=excluded.version,
                        last_seen=excluded.last_seen,
                        last_seen_epoch=excluded.last_seen_epoch,
                        last_sent_at=excluded.last_sent_at,
                        services_json=excluded.services_json,
                        metrics_json=excluded.metrics_json
                    """,
                    (
                        node_id, node_name, hostname, version, now_text, now_text,
                        now_epoch, sent_at, "", services_json, metrics_json,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO fleet_heartbeats
                        (node_id, received_at, received_epoch, sent_at, metrics_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (node_id, now_text, now_epoch, sent_at, metrics_json),
                )
                # Keep at most 2,000 samples per node and seven days of history.
                conn.execute(
                    """
                    DELETE FROM fleet_heartbeats
                    WHERE node_id=? AND id NOT IN (
                        SELECT id FROM fleet_heartbeats
                        WHERE node_id=? ORDER BY received_epoch DESC LIMIT 2000
                    )
                    """,
                    (node_id, node_id),
                )
                conn.execute(
                    "DELETE FROM fleet_heartbeats WHERE received_epoch < ?",
                    (now_epoch - 7 * 24 * 60 * 60,),
                )
                conn.commit()
                return True
            finally:
                conn.close()

    def nodes(self, offline_after_seconds: int = 90) -> list[dict[str, Any]]:
        try:
            threshold = max(30, min(int(offline_after_seconds), 3600))
        except (TypeError, ValueError):
            threshold = 90
        now = time.time()
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM fleet_nodes ORDER BY node_name COLLATE NOCASE, node_id"
                ).fetchall()
            finally:
                conn.close()
        result = []
        for row in rows:
            age = max(0, int(now - float(row["last_seen_epoch"])))
            result.append({
                "node_id": row["node_id"],
                "node_name": row["node_name"],
                "hostname": row["hostname"],
                "version": row["version"],
                "first_seen": row["first_seen"],
                "last_seen": row["last_seen"],
                "age_seconds": age,
                "status": "online" if age <= threshold else "offline",
                "services": json.loads(row["services_json"] or "{}"),
                "metrics": json.loads(row["metrics_json"] or "{}"),
            })
        return result

    def history(self, node_id: str, limit: int = 120) -> list[dict[str, Any]]:
        if not valid_node_id(node_id):
            return []
        try:
            bounded = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            bounded = 120
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    """
                    SELECT received_at, sent_at, metrics_json
                    FROM fleet_heartbeats WHERE node_id=?
                    ORDER BY received_epoch DESC LIMIT ?
                    """,
                    (node_id, bounded),
                ).fetchall()
            finally:
                conn.close()
        return [
            {
                "received_at": row["received_at"],
                "sent_at": row["sent_at"],
                "metrics": json.loads(row["metrics_json"] or "{}"),
            }
            for row in rows
        ]


_FLEET_STORE: FleetStore | None = None
_FLEET_STORE_PATH = ""


def get_fleet_store() -> FleetStore:
    global _FLEET_STORE, _FLEET_STORE_PATH
    path = os.environ.get("FLEET_DB_PATH", DEFAULT_DB_PATH)
    if _FLEET_STORE is None or _FLEET_STORE_PATH != path:
        _FLEET_STORE = FleetStore(path)
        _FLEET_STORE_PATH = path
    return _FLEET_STORE


def reset_fleet_store() -> None:
    """Test helper; production callers should use get_fleet_store()."""
    global _FLEET_STORE, _FLEET_STORE_PATH
    _FLEET_STORE = None
    _FLEET_STORE_PATH = ""
