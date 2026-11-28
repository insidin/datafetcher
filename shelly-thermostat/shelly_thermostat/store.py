"""SQLite storage shared by the processes (WAL: one writer + concurrent readers).

samples(ts, kind, value)  append-only time series; its implicit rowid is the stream cursor
state(key, value, ts)     latest non-numeric facts (controller status, mode, device online, heartbeats)
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path


def periods(samples: list[tuple[float, float]], since: float, now: float) -> list[dict]:
    """Collapse plug samples [(ts, 0/1)] into on/off periods clipped to [since, now].
    samples may start with one sample before `since` that seeds the initial state."""
    out: list[dict] = []
    for ts, v in samples:
        on = bool(v)
        ts = max(ts, since)
        if out and out[-1]["on"] == on:
            continue
        if out:
            out[-1]["end"] = ts
        out.append({"on": on, "start": ts, "end": now})
    return out


def thin(pts: list[list[float]], max_points: int) -> list[list[float]]:
    """Evenly downsample, always keeping the first and last point."""
    n = len(pts)
    if n <= max_points or max_points < 2:
        return pts
    return [pts[round(i * (n - 1) / (max_points - 1))] for i in range(max_points)]


class Store:
    def __init__(self, path: str) -> None:
        if str(path) != ":memory:":
            Path(path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self.lock = threading.Lock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS samples (ts REAL, kind TEXT, value REAL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS ix ON samples (kind, ts)")
            self.db.execute("CREATE TABLE IF NOT EXISTS state "
                            "(key TEXT PRIMARY KEY, value TEXT, ts REAL)")
            self.db.commit()

    # ---- writes
    def add(self, kind: str, value: float, ts: float | None = None) -> None:
        with self.lock:
            self.db.execute("INSERT INTO samples VALUES (?,?,?)", (ts or time.time(), kind, value))
            self.db.commit()

    def set_state(self, key: str, value: str, ts: float | None = None) -> None:
        with self.lock:
            self.db.execute("INSERT INTO state VALUES (?,?,?) ON CONFLICT(key) DO UPDATE "
                            "SET value=excluded.value, ts=excluded.ts", (key, value, ts or time.time()))
            self.db.commit()

    # ---- reads
    def cursor(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COALESCE(MAX(rowid), 0) FROM samples").fetchone()[0]

    def since(self, cursor: int, limit: int = 500) -> list[tuple[int, float, str, float]]:
        """Samples newer than `cursor`: [(rowid, ts, kind, value)] in insertion order."""
        with self.lock:
            return self.db.execute("SELECT rowid, ts, kind, value FROM samples WHERE rowid > ? "
                                   "ORDER BY rowid LIMIT ?", (cursor, limit)).fetchall()

    def state_all(self) -> dict[str, dict]:
        with self.lock:
            rows = self.db.execute("SELECT key, value, ts FROM state").fetchall()
        return {k: {"value": v, "ts": ts} for k, v, ts in rows}

    def last_values(self) -> dict[str, list[float]]:
        """Most recent sample per kind: {kind: [value, ts]}."""
        with self.lock:
            rows = self.db.execute("SELECT kind, value, MAX(ts) FROM samples GROUP BY kind").fetchall()
        return {k: [v, ts] for k, v, ts in rows}

    def history(self, hours: float, max_points: int = 1500) -> tuple[int, dict[str, list[list[float]]]]:
        """(cursor, series). Series only holds rows with rowid <= cursor, so a stream resumed
        from `cursor` neither misses nor repeats a sample."""
        since = time.time() - hours * 3600
        with self.lock:
            cur = self.db.execute("SELECT COALESCE(MAX(rowid), 0) FROM samples").fetchone()[0]
            rows = self.db.execute("SELECT kind, ts, value FROM samples WHERE ts >= ? AND rowid <= ? "
                                   "ORDER BY ts", (since, cur)).fetchall()
        out: dict[str, list[list[float]]] = {}
        for kind, ts, v in rows:
            out.setdefault(kind, []).append([round(ts, 1), v])
        return cur, {k: thin(p, max_points) for k, p in out.items()}

    def periods(self, hours: float) -> dict:
        now = time.time()
        since = now - hours * 3600
        with self.lock:
            seed = self.db.execute("SELECT ts, value FROM samples WHERE kind='plug' AND ts < ? "
                                   "ORDER BY ts DESC LIMIT 1", (since,)).fetchone()
            rows = self.db.execute("SELECT ts, value FROM samples WHERE kind='plug' AND ts >= ? "
                                   "ORDER BY ts", (since,)).fetchall()
            en = self.db.execute("SELECT value FROM samples WHERE kind='energy' AND ts >= ? "
                                 "ORDER BY ts", (since,)).fetchall()
        ps = periods(([seed] if seed else []) + list(rows), since, now)
        vals = [r[0] for r in en]    # cumulative Wh counter: sum positive deltas, ignore resets
        wh = sum(max(b - a, 0.0) for a, b in zip(vals, vals[1:]))
        return {"periods": ps, "on_seconds": sum(p["end"] - p["start"] for p in ps if p["on"]),
                "switch_ons": sum(1 for p in ps if p["on"]), "energy_wh": round(wh, 3)}
