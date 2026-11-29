"""Хранилище на SQLite: пользователи, разборы, дневник, лимиты."""
from __future__ import annotations

import json
import os
from typing import Any

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id    INTEGER PRIMARY KEY,
    goal_kcal  INTEGER NOT NULL DEFAULT 2000,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS analyses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    file_id    TEXT,
    data       TEXT NOT NULL,
    saved      INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS entries (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    day        TEXT NOT NULL,
    dish       TEXT NOT NULL,
    grams      REAL NOT NULL,
    kcal       REAL NOT NULL,
    protein    REAL NOT NULL,
    fat        REAL NOT NULL,
    carbs      REAL NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_entries_user_day ON entries (user_id, day);
CREATE TABLE IF NOT EXISTS usage (
    user_id INTEGER NOT NULL,
    day     TEXT NOT NULL,
    count   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
"""


class Database:
    def __init__(self, path: str):
        self.path = path
        self._db: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.executescript(SCHEMA)
        # старые разборы нужны только для кнопок под свежими сообщениями
        await self._db.execute("DELETE FROM analyses WHERE created_at < datetime('now', '-30 days')")
        await self._db.commit()

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    @property
    def db(self) -> aiosqlite.Connection:
        assert self._db is not None, "Database.connect() не вызван"
        return self._db

    # --- пользователи ---
    async def ensure_user(self, user_id: int) -> None:
        await self.db.execute("INSERT OR IGNORE INTO users (user_id) VALUES (?)", (user_id,))
        await self.db.commit()

    async def get_goal(self, user_id: int) -> int:
        cur = await self.db.execute("SELECT goal_kcal FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return int(row["goal_kcal"]) if row else 2000

    async def set_goal(self, user_id: int, goal: int) -> None:
        await self.db.execute(
            "INSERT INTO users (user_id, goal_kcal) VALUES (?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET goal_kcal = excluded.goal_kcal",
            (user_id, goal),
        )
        await self.db.commit()

    # --- лимиты ---
    async def get_usage(self, user_id: int, day: str) -> int:
        cur = await self.db.execute(
            "SELECT count FROM usage WHERE user_id = ? AND day = ?", (user_id, day)
        )
        row = await cur.fetchone()
        return int(row["count"]) if row else 0

    async def add_usage(self, user_id: int, day: str) -> None:
        await self.db.execute(
            "INSERT INTO usage (user_id, day, count) VALUES (?, ?, 1) "
            "ON CONFLICT(user_id, day) DO UPDATE SET count = count + 1",
            (user_id, day),
        )
        await self.db.commit()

    # --- разборы (то, что видно под сообщением с кнопками) ---
    async def save_analysis(self, user_id: int, file_id: str | None, data: dict) -> int:
        cur = await self.db.execute(
            "INSERT INTO analyses (user_id, file_id, data) VALUES (?, ?, ?)",
            (user_id, file_id, json.dumps(data, ensure_ascii=False)),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def get_analysis(self, user_id: int, analysis_id: int) -> dict[str, Any] | None:
        cur = await self.db.execute(
            "SELECT * FROM analyses WHERE id = ? AND user_id = ?", (analysis_id, user_id)
        )
        row = await cur.fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "file_id": row["file_id"],
            "saved": bool(row["saved"]),
            "data": json.loads(row["data"]),
        }

    async def update_analysis(self, analysis_id: int, data: dict) -> None:
        await self.db.execute(
            "UPDATE analyses SET data = ? WHERE id = ?",
            (json.dumps(data, ensure_ascii=False), analysis_id),
        )
        await self.db.commit()

    async def delete_analysis(self, user_id: int, analysis_id: int) -> None:
        await self.db.execute(
            "DELETE FROM analyses WHERE id = ? AND user_id = ?", (analysis_id, user_id)
        )
        await self.db.commit()

    # --- дневник ---
    async def add_entry_from_analysis(self, user_id: int, analysis_id: int, day: str) -> bool:
        """Атомарно переносит разбор в дневник. False, если уже добавлен или не найден."""
        cur = await self.db.execute(
            "UPDATE analyses SET saved = 1 WHERE id = ? AND user_id = ? AND saved = 0",
            (analysis_id, user_id),
        )
        if cur.rowcount == 0:
            await self.db.rollback()
            return False
        cur = await self.db.execute("SELECT data FROM analyses WHERE id = ?", (analysis_id,))
        data = json.loads((await cur.fetchone())["data"])
        t = data["total"]
        await self.db.execute(
            "INSERT INTO entries (user_id, day, dish, grams, kcal, protein, fat, carbs) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, day, data["dish"], t["grams"], t["kcal"], t["protein"], t["fat"], t["carbs"]),
        )
        await self.db.commit()
        return True

    async def day_entries(self, user_id: int, day: str) -> list[aiosqlite.Row]:
        cur = await self.db.execute(
            "SELECT * FROM entries WHERE user_id = ? AND day = ? ORDER BY id", (user_id, day)
        )
        return list(await cur.fetchall())

    async def delete_last_entry(self, user_id: int, day: str) -> bool:
        cur = await self.db.execute(
            "DELETE FROM entries WHERE id = (SELECT MAX(id) FROM entries WHERE user_id = ? AND day = ?)",
            (user_id, day),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def clear_day(self, user_id: int, day: str) -> int:
        cur = await self.db.execute(
            "DELETE FROM entries WHERE user_id = ? AND day = ?", (user_id, day)
        )
        await self.db.commit()
        return cur.rowcount

    async def kcal_by_days(self, user_id: int, days: list[str]) -> dict[str, float]:
        marks = ",".join("?" * len(days))
        cur = await self.db.execute(
            f"SELECT day, SUM(kcal) AS kcal FROM entries WHERE user_id = ? AND day IN ({marks}) GROUP BY day",
            (user_id, *days),
        )
        return {r["day"]: float(r["kcal"]) for r in await cur.fetchall()}
