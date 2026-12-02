"""
Записите на измерванията – SQLite, в реда на въвеждане.

Всяка разпозната мярка е нов ред. Нова мярка за същата позиция ЗАМЕСТВА старата
(replaced=1) – старата не се показва и не участва в разликите. „Изтрий“ маркира последния
активен запис като изтрит (deleted=1) – позицията остава празна (НЕ се връща старата стойност).
Заменените и изтритите редове остават в базата за справка.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path

log = logging.getLogger("storage")

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    station   TEXT NOT NULL,
    garment   INTEGER NOT NULL,
    key       TEXT NOT NULL,
    label     TEXT NOT NULL,
    value     REAL NOT NULL,
    text      TEXT,
    deleted   INTEGER NOT NULL DEFAULT 0,
    deleted_ts TEXT
);
CREATE INDEX IF NOT EXISTS ix_entries_station ON entries(station, garment, id);
CREATE TABLE IF NOT EXISTS stations (
    station TEXT PRIMARY KEY,
    garment INTEGER NOT NULL DEFAULT 1
);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Storage:
    def __init__(self, path: str) -> None:
        p = Path(path)
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(p, check_same_thread=False, isolation_level=None)
        except (PermissionError, sqlite3.OperationalError):
            p = Path(__file__).with_name("data") / "measurements.db"
            p.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(p, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(entries)")}
        if "replaced" not in cols:                      # миграция на стара база
            self.db.execute("ALTER TABLE entries ADD COLUMN replaced INTEGER NOT NULL DEFAULT 0")
        self.path = p
        log.info("База с измервания: %s", p)

    # ---------------------------------------------------------------- изделие
    def garment(self, station: str) -> int:
        row = self.db.execute("SELECT garment FROM stations WHERE station=?", (station,)).fetchone()
        if row:
            return row["garment"]
        self.db.execute("INSERT INTO stations(station, garment) VALUES (?, 1)", (station,))
        return 1

    def next_garment(self, station: str, only_if_used: bool = False) -> int:
        """Ново изделие. only_if_used=True → само ако текущото има записи (без празни изделия)."""
        if only_if_used and not self.entries(station):
            return self.garment(station)
        g = self.garment(station) + 1
        self.db.execute("UPDATE stations SET garment=? WHERE station=?", (g, station))
        return g

    # ----------------------------------------------------------------- записи
    def add(self, station: str, key: str, label: str, value: float, text: str) -> int:
        # старата мярка за същата позиция в текущото изделие се заменя
        self.db.execute("UPDATE entries SET replaced=1 WHERE station=? AND garment=? AND key=? "
                        "AND deleted=0 AND replaced=0", (station, self.garment(station), key))
        cur = self.db.execute(
            "INSERT INTO entries(ts, station, garment, key, label, value, text) VALUES (?,?,?,?,?,?,?)",
            (_now(), station, self.garment(station), key, label, value, text))
        return cur.lastrowid

    def delete_last(self, station: str) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM entries WHERE station=? AND garment=? AND deleted=0 AND replaced=0 "
            "ORDER BY id DESC LIMIT 1",
            (station, self.garment(station))).fetchone()
        if not row:
            return None
        self.db.execute("UPDATE entries SET deleted=1, deleted_ts=? WHERE id=?", (_now(), row["id"]))
        return dict(row)

    def entries(self, station: str, garment: int | None = None) -> list[dict]:
        g = self.garment(station) if garment is None else garment
        rows = self.db.execute(
            "SELECT id, ts, key, label, value, text FROM entries "
            "WHERE station=? AND garment=? AND deleted=0 AND replaced=0 ORDER BY id", (station, g)).fetchall()
        return [dict(r) for r in rows]

    def current_values(self, station: str) -> dict[str, float]:
        vals: dict[str, float] = {}
        for e in self.entries(station):          # по ред → последният печели
            vals[e["key"]] = e["value"]
        return vals

    def export(self, station: str | None = None, include_deleted: bool = False, limit: int = 100000) -> list[dict]:
        q = "SELECT * FROM entries WHERE 1=1"
        args: list = []
        if station:
            q += " AND station=?"
            args.append(station)
        if not include_deleted:
            q += " AND deleted=0 AND replaced=0"
        q += " ORDER BY id LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.db.execute(q, args).fetchall()]
