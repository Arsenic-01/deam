"""SQLite persistence layer for PowerGrid telemetry history and event logs."""

from __future__ import annotations

import csv
import io
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def _lttb_downsample(
    points: List[Dict[str, Any]], threshold: int
) -> List[Dict[str, Any]]:
    """Largest-Triangle-Three-Buckets downsampling preserving peaks & dips."""
    n = len(points)
    if threshold <= 2 or n <= threshold:
        return points

    sampled: List[Dict[str, Any]] = [points[0]]
    bucket_size = (n - 2) / (threshold - 2)
    a = 0

    for i in range(threshold - 2):
        # Average point of next bucket
        avg_start = int((i + 1) * bucket_size) + 1
        avg_end = min(int((i + 2) * bucket_size) + 1, n)
        avg_span = max(1, avg_end - avg_start)
        avg_x = sum(points[j]["ts_epoch"] for j in range(avg_start, avg_end)) / avg_span
        avg_y = sum(points[j]["current_load"] for j in range(avg_start, avg_end)) / avg_span

        # Pick point in current bucket forming largest triangle area
        range_start = int(i * bucket_size) + 1
        range_end = min(int((i + 1) * bucket_size) + 1, n - 1)
        ax, ay = points[a]["ts_epoch"], points[a]["current_load"]

        best_idx = range_start
        max_area = -1.0
        for j in range(range_start, range_end):
            area = abs(
                (ax - avg_x) * (points[j]["current_load"] - ay)
                - (ax - points[j]["ts_epoch"]) * (avg_y - ay)
            )
            if area > max_area:
                max_area = area
                best_idx = j

        sampled.append(points[best_idx])
        a = best_idx

    sampled.append(points[-1])
    return sampled


class PowerStore:
    """Thread-safe SQLite store with retention pruning and CSV export helpers."""

    def __init__(
        self,
        db_path: Path,
        event_retention: int = 500,
        history_retention: int = 2000,
    ) -> None:
        self.db_path = Path(db_path)
        self.event_retention = event_retention
        self.history_retention = history_retention
        self._lock = threading.Lock()
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _ensure_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS telemetry_samples (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts_epoch REAL NOT NULL,
                        ts_label TEXT NOT NULL,
                        ts_iso TEXT NOT NULL,
                        available_power INTEGER NOT NULL,
                        current_load INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        source TEXT NOT NULL,
                        active_count INTEGER NOT NULL DEFAULT 0,
                        shed_count INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_telemetry_ts
                    ON telemetry_samples(ts_epoch)
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts_epoch REAL NOT NULL,
                        ts_time TEXT NOT NULL,
                        category TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        message TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_events_ts
                    ON events(ts_epoch)
                    """
                )
                conn.commit()

    def record_telemetry(
        self,
        ts_epoch: float,
        available_power: int,
        current_load: int,
        status: str,
        source: str,
        active_count: int = 0,
        shed_count: int = 0,
    ) -> Dict[str, Any]:
        dt_local = datetime.fromtimestamp(ts_epoch)
        ts_label = dt_local.strftime("%H:%M:%S")
        ts_iso = datetime.fromtimestamp(ts_epoch, tz=timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO telemetry_samples
                        (ts_epoch, ts_label, ts_iso, available_power, current_load,
                         status, source, active_count, shed_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts_epoch,
                        ts_label,
                        ts_iso,
                        available_power,
                        current_load,
                        status,
                        source,
                        active_count,
                        shed_count,
                    ),
                )
                conn.execute(
                    """
                    DELETE FROM telemetry_samples
                    WHERE id NOT IN (
                        SELECT id FROM telemetry_samples
                        ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (self.history_retention,),
                )
                conn.commit()
        return {
            "ts_epoch": ts_epoch,
            "ts_label": ts_label,
            "ts_iso": ts_iso,
            "available_power": available_power,
            "current_load": current_load,
            "status": status,
            "source": source,
            "active_count": active_count,
            "shed_count": shed_count,
        }

    def record_event(
        self,
        message: str,
        category: str = "system",
        severity: str = "info",
        ts_epoch: Optional[float] = None,
    ) -> Dict[str, Any]:
        epoch = ts_epoch if ts_epoch is not None else time.time()
        ts_time = datetime.fromtimestamp(epoch).strftime("%H:%M:%S")
        with self._lock:
            with self._connect() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO events (ts_epoch, ts_time, category, severity, message)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (epoch, ts_time, category, severity, message),
                )
                event_id = cursor.lastrowid
                conn.execute(
                    """
                    DELETE FROM events
                    WHERE id NOT IN (
                        SELECT id FROM events
                        ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (self.event_retention,),
                )
                conn.commit()
        return {
            "id": event_id,
            "ts_epoch": epoch,
            "ts_time": ts_time,
            "category": category,
            "severity": severity,
            "message": message,
        }

    def get_recent_telemetry(
        self, minutes: Optional[float] = None, limit: int = 300
    ) -> List[Dict[str, Any]]:
        limit = max(3, min(limit, self.history_retention))
        with self._lock:
            with self._connect() as conn:
                if minutes is not None and minutes > 0:
                    cutoff = time.time() - (minutes * 60.0)
                    rows = conn.execute(
                        """
                        SELECT ts_epoch, ts_label, ts_iso, available_power, current_load,
                               status, source, active_count, shed_count
                        FROM telemetry_samples
                        WHERE ts_epoch >= ?
                        ORDER BY ts_epoch DESC
                        LIMIT ?
                        """,
                        (cutoff, self.history_retention),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT ts_epoch, ts_label, ts_iso, available_power, current_load,
                               status, source, active_count, shed_count
                        FROM telemetry_samples
                        ORDER BY ts_epoch DESC
                        LIMIT ?
                        """,
                        (self.history_retention,),
                    ).fetchall()
        # Chronological order, then LTTB downsample if over chart point budget
        ordered = [dict(row) for row in reversed(rows)]
        return _lttb_downsample(ordered, limit)

    def get_recent_events(
        self,
        category: Optional[str] = None,
        search: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        limit = max(1, min(limit, self.event_retention))
        clauses: List[str] = []
        params: List[Any] = []

        if category and category.lower() not in ("all", ""):
            cat = category.lower()
            if cat == "error":
                clauses.append("(severity = 'error' OR category = 'error')")
            else:
                clauses.append("category = ?")
                params.append(cat)

        if search and search.strip():
            clauses.append("LOWER(message) LIKE ?")
            params.append(f"%{search.strip().lower()}%")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    f"""
                    SELECT id, ts_epoch, ts_time, category, severity, message
                    FROM events
                    {where_sql}
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    params,
                ).fetchall()
        return [dict(row) for row in rows]

    def clear_events(self) -> int:
        with self._lock:
            with self._connect() as conn:
                cursor = conn.execute("DELETE FROM events")
                deleted = cursor.rowcount or 0
                conn.commit()
        return deleted

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS sample_count,
                        COALESCE(MAX(current_load), 0) AS peak_load,
                        COALESCE(AVG(current_load), 0) AS avg_load
                    FROM telemetry_samples
                    """
                ).fetchone()

                ev_rows = conn.execute(
                    """
                    SELECT category, COUNT(*) AS cnt
                    FROM events
                    GROUP BY category
                    """
                ).fetchall()

                # Compute approximate energy delivered (Wh) via trapezoidal rule
                # Cap gaps at 60s so offline periods don't inflate kWh
                energy_rows = conn.execute(
                    """
                    SELECT ts_epoch, current_load
                    FROM telemetry_samples
                    ORDER BY ts_epoch ASC
                    """
                ).fetchall()

        energy_wh = 0.0
        prev = None
        for sample in energy_rows:
            if prev is not None:
                dt = sample["ts_epoch"] - prev["ts_epoch"]
                if 0 < dt <= 60.0:
                    avg_w = 0.5 * (prev["current_load"] + sample["current_load"])
                    energy_wh += avg_w * (dt / 3600.0)
            prev = sample

        counts = {r["category"]: r["cnt"] for r in ev_rows}
        return {
            "sample_count": int(row["sample_count"]) if row else 0,
            "peak_load": int(row["peak_load"]) if row else 0,
            "avg_load": round(float(row["avg_load"]), 1) if row else 0.0,
            "energy_wh": round(energy_wh, 2),
            "shed_events": int(counts.get("shed", 0)),
            "restore_events": int(counts.get("restore", 0)),
            "command_events": int(counts.get("command", 0)),
        }

    def export_telemetry_csv(self) -> str:
        rows = self.get_recent_telemetry(minutes=None, limit=self.history_retention)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "timestamp_iso",
                "time_local",
                "available_power_w",
                "current_load_w",
                "headroom_w",
                "status",
                "source",
                "active_devices",
                "shed_devices",
            ]
        )
        for r in rows:
            writer.writerow(
                [
                    r["ts_iso"],
                    r["ts_label"],
                    r["available_power"],
                    r["current_load"],
                    r["available_power"] - r["current_load"],
                    r["status"],
                    r["source"],
                    r["active_count"],
                    r["shed_count"],
                ]
            )
        return buf.getvalue()

    def export_events_csv(self) -> str:
        rows = self.get_recent_events(limit=self.event_retention)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "time_local", "category", "severity", "message"])
        for r in rows:
            writer.writerow(
                [r["id"], r["ts_time"], r["category"], r["severity"], r["message"]]
            )
        return buf.getvalue()
