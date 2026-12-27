"""Speichert Messwerte in SQLite und liefert Verlauf sowie Tagesbilanzen."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .ecoflow import StreamState
from .models import LiveValues

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts TEXT NOT NULL,
    pv_w REAL, inject_w REAL, battery_w REAL, soc REAL, temp_c REAL
);
CREATE INDEX IF NOT EXISTS samples_ts ON samples(ts);
CREATE TABLE IF NOT EXISTS stream_samples (
    ts TEXT NOT NULL,
    pv_w REAL, battery_w REAL, soc REAL, feed_in_w REAL, grid_w REAL, load_w REAL
);
CREATE INDEX IF NOT EXISTS stream_samples_ts ON stream_samples(ts);
CREATE TABLE IF NOT EXISTS home_samples (
    ts TEXT NOT NULL, sn TEXT NOT NULL,
    soc REAL, pv_w REAL, out_w REAL, battery_w REAL
);
CREATE INDEX IF NOT EXISTS home_samples_ts ON home_samples(sn, ts);
CREATE TABLE IF NOT EXISTS shelly_samples (
    ts TEXT NOT NULL, name TEXT NOT NULL, power_w REAL
);
CREATE INDEX IF NOT EXISTS shelly_samples_ts ON shelly_samples(name, ts);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meter_readings (
    day TEXT PRIMARY KEY, kwh REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    ts TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def add_sample(self, v: LiveValues) -> None:
        self.db.execute(
            "INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?)",
            (
                v.timestamp.astimezone(timezone.utc).isoformat(),
                v.pv_w, v.inject_w, v.battery_w, v.soc_percent, v.temperature_c,
            ),
        )
        self.db.commit()

    def add_stream_sample(self, s: StreamState) -> None:
        self.db.execute(
            "INSERT INTO stream_samples VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                s.timestamp.astimezone(timezone.utc).isoformat(),
                s.pv_w, s.battery_w, s.soc_percent, s.feed_in_w, s.grid_w, s.load_w,
            ),
        )
        self.db.commit()

    def stream_history(self, since: datetime, max_points: int = 500) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM stream_samples WHERE ts >= ? ORDER BY ts",
            (since.astimezone(timezone.utc).isoformat(),),
        ).fetchall()
        step = max(1, len(rows) // max_points)
        return [dict(r) for r in rows[::step]]

    def grid_energy(self, since: datetime) -> dict[str, float]:
        """Netzbezug und -einspeisung aus den Smart-Meter-Werten (Wh)."""
        rows = self.db.execute(
            "SELECT ts, grid_w FROM stream_samples WHERE ts >= ? AND grid_w IS NOT NULL ORDER BY ts",
            (since.astimezone(timezone.utc).isoformat(),),
        ).fetchall()
        out = {"grid_import_wh": 0.0, "grid_export_wh": 0.0}
        for a, b in zip(rows, rows[1:]):
            dt_h = (datetime.fromisoformat(b["ts"]) - datetime.fromisoformat(a["ts"])).total_seconds() / 3600
            if dt_h <= 0 or dt_h > 0.5:
                continue
            e = (a["grid_w"] + b["grid_w"]) / 2 * dt_h
            out["grid_import_wh" if e > 0 else "grid_export_wh"] += abs(e)
        return {k: round(v, 1) for k, v in out.items()}

    # --- Hausansicht: weitere EcoFlow-Geräte, Zählerstände --------------------------------------

    def add_home_sample(
        self, ts: datetime, sn: str, soc: float | None, pv_w: float | None, out_w: float | None,
        battery_w: float | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO home_samples VALUES (?, ?, ?, ?, ?, ?)",
            (ts.astimezone(timezone.utc).isoformat(), sn, soc, pv_w, out_w, battery_w),
        )
        self.db.commit()

    def home_history(self, sn: str, since: datetime, max_points: int = 300) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT ts, soc, pv_w, out_w FROM home_samples WHERE sn = ? AND ts >= ? ORDER BY ts",
            (sn, since.astimezone(timezone.utc).isoformat()),
        ).fetchall()
        step = max(1, len(rows) // max_points)
        return [dict(r) for r in rows[::step]]

    def _integrate(self, query: str, params: tuple, columns: list[str]) -> dict[str, float]:
        """Trapezregel über positive Werte je Spalte (Wh). Lücken > 30 min werden nicht überbrückt."""
        rows = self.db.execute(query, params).fetchall()
        out = {c: 0.0 for c in columns}
        for a, b in zip(rows, rows[1:]):
            dt_h = (datetime.fromisoformat(b["ts"]) - datetime.fromisoformat(a["ts"])).total_seconds() / 3600
            if dt_h <= 0 or dt_h > 0.5:
                continue
            for c in columns:
                if a[c] is None or b[c] is None:
                    continue
                out[c] += max(0.0, (a[c] + b[c]) / 2) * dt_h
        return {k: round(v, 1) for k, v in out.items()}

    def home_energy(self, sn: str, since: datetime) -> dict[str, float]:
        e = self._integrate(
            "SELECT ts, pv_w, out_w FROM home_samples WHERE sn = ? AND ts >= ? ORDER BY ts",
            (sn, since.astimezone(timezone.utc).isoformat()), ["pv_w", "out_w"],
        )
        return {"pv_wh": e["pv_w"], "out_wh": e["out_w"]}

    def stream_feed_energy(self, since: datetime) -> float:
        e = self._integrate(
            "SELECT ts, feed_in_w FROM stream_samples WHERE ts >= ? ORDER BY ts",
            (since.astimezone(timezone.utc).isoformat(),), ["feed_in_w"],
        )
        return e["feed_in_w"]

    def add_shelly_sample(self, ts: datetime, name: str, power_w: float) -> None:
        self.db.execute(
            "INSERT INTO shelly_samples VALUES (?, ?, ?)", (ts.astimezone(timezone.utc).isoformat(), name, power_w)
        )
        self.db.commit()

    def shelly_energy(self, name: str, since: datetime) -> dict[str, float]:
        """Bezug (positiv) und Rücklieferung (negativ) getrennt aufsummiert, in Wh."""
        rows = self.db.execute(
            "SELECT ts, power_w FROM shelly_samples WHERE name = ? AND ts >= ? AND power_w IS NOT NULL ORDER BY ts",
            (name, since.astimezone(timezone.utc).isoformat()),
        ).fetchall()
        out = {"import_wh": 0.0, "export_wh": 0.0}
        for a, b in zip(rows, rows[1:]):
            dt_h = (datetime.fromisoformat(b["ts"]) - datetime.fromisoformat(a["ts"])).total_seconds() / 3600
            if dt_h <= 0 or dt_h > 0.5:
                continue
            e = (a["power_w"] + b["power_w"]) / 2 * dt_h
            out["import_wh" if e > 0 else "export_wh"] += abs(e)
        return {k: round(v, 1) for k, v in out.items()}

    _SERIES = {
        ("samples", "inject_w"), ("samples", "pv_w"), ("stream_samples", "feed_in_w"), ("stream_samples", "pv_w"), ("stream_samples", "grid_w"),
        ("home_samples", "out_w"), ("home_samples", "pv_w"), ("shelly_samples", "power_w"),
    }

    def power_series(self, table: str, column: str, since: datetime, key: str | None = None) -> list[tuple[str, float]]:
        """Zeitreihe (ts, W) einer Messgröße; ``key`` filtert Gerät (home_samples.sn / shelly_samples.name)."""
        if (table, column) not in self._SERIES:
            raise ValueError(f"unbekannte Zeitreihe {table}.{column}")
        sql = f"SELECT ts, {column} FROM {table} WHERE ts >= ?"
        params: list[Any] = [since.astimezone(timezone.utc).isoformat()]
        if key is not None:
            sql += " AND " + ("sn" if table == "home_samples" else "name") + " = ?"
            params.append(key)
        return [(r[0], r[1]) for r in self.db.execute(sql + " ORDER BY ts", params)]

    def get_setting(self, key: str) -> Any:
        import json
        row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_setting(self, key: str, value: Any) -> None:
        import json
        self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value)))
        self.db.commit()

    def set_meter_reading(self, day: str, kwh: float) -> None:
        self.db.execute("INSERT OR REPLACE INTO meter_readings VALUES (?, ?)", (day, kwh))
        self.db.commit()

    def delete_meter_reading(self, day: str) -> None:
        self.db.execute("DELETE FROM meter_readings WHERE day = ?", (day,))
        self.db.commit()

    def meter_readings(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT day, kwh FROM meter_readings ORDER BY day")]

    def add_event(self, level: str, message: str, ts: datetime | None = None) -> None:
        ts = (ts or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self.db.execute("INSERT INTO events VALUES (?, ?, ?)", (ts.isoformat(), level, message))
        self.db.commit()

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def events_since(self, since: datetime) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM events WHERE ts >= ? ORDER BY ts", (since.astimezone(timezone.utc).isoformat(),)
        )
        return [dict(r) for r in rows]

    def last_event(self, prefix: str) -> dict[str, Any] | None:
        row = self.db.execute(
            "SELECT * FROM events WHERE message LIKE ? ORDER BY ts DESC LIMIT 1", (prefix + "%",)
        ).fetchone()
        return dict(row) if row else None

    def history(self, since: datetime, max_points: int = 500) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM samples WHERE ts >= ? ORDER BY ts",
            (since.astimezone(timezone.utc).isoformat(),),
        ).fetchall()
        step = max(1, len(rows) // max_points)
        return [dict(r) for r in rows[::step]]

    def energy(self, since: datetime, until: datetime | None = None) -> dict[str, float]:
        """Integriert Leistung über die Zeit (Trapezregel) zu Energie in Wh."""
        query = "SELECT ts, pv_w, inject_w, battery_w FROM samples WHERE ts >= ?"
        params = [since.astimezone(timezone.utc).isoformat()]
        if until is not None:
            query += " AND ts < ?"
            params.append(until.astimezone(timezone.utc).isoformat())
        rows = self.db.execute(query + " ORDER BY ts", params).fetchall()
        out = {"pv_wh": 0.0, "inject_wh": 0.0, "charge_wh": 0.0, "discharge_wh": 0.0}
        for a, b in zip(rows, rows[1:]):
            dt_h = (datetime.fromisoformat(b["ts"]) - datetime.fromisoformat(a["ts"])).total_seconds() / 3600
            if dt_h <= 0 or dt_h > 0.5:  # Lücken (Gerät offline) nicht überbrücken
                continue
            out["pv_wh"] += (a["pv_w"] + b["pv_w"]) / 2 * dt_h
            out["inject_wh"] += (a["inject_w"] + b["inject_w"]) / 2 * dt_h
            bat = (a["battery_w"] + b["battery_w"]) / 2 * dt_h
            out["charge_wh" if bat > 0 else "discharge_wh"] += abs(bat)
        return {k: round(v, 1) for k, v in out.items()}

    def prune(self, retention_days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
        cur = self.db.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
        self.db.execute("DELETE FROM stream_samples WHERE ts < ?", (cutoff,))
        self.db.execute("DELETE FROM home_samples WHERE ts < ?", (cutoff,))
        self.db.execute("DELETE FROM shelly_samples WHERE ts < ?", (cutoff,))
        self.db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
        self.db.commit()
        return cur.rowcount
