"""Хранилище на PostgreSQL (asyncpg): пользователи, разборы, дневник, лимиты."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any

import asyncpg

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id    BIGINT PRIMARY KEY,
    goal_kcal  INTEGER NOT NULL DEFAULT 2000,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS premium_until TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS referred_by BIGINT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS ref_rewarded BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS full_name TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS source TEXT;
CREATE TABLE IF NOT EXISTS campaigns (
    tag        TEXT PRIMARY KEY,
    bonus_days INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS gifts (
    code       TEXT PRIMARY KEY,
    days       INTEGER NOT NULL,
    max_uses   INTEGER NOT NULL DEFAULT 1,
    used       INTEGER NOT NULL DEFAULT 0,
    created_by BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS gift_redemptions (
    code    TEXT NOT NULL,
    user_id BIGINT NOT NULL,
    at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (code, user_id)
);
CREATE TABLE IF NOT EXISTS payments (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT NOT NULL,
    plan       TEXT NOT NULL,
    days       INTEGER NOT NULL,
    stars      INTEGER NOT NULL,
    charge_id  TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS analyses (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT NOT NULL,
    file_id    TEXT,
    data       JSONB NOT NULL,
    saved      BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS entries (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT NOT NULL,
    day        DATE NOT NULL,
    dish       TEXT NOT NULL,
    grams      DOUBLE PRECISION NOT NULL,
    kcal       DOUBLE PRECISION NOT NULL,
    protein    DOUBLE PRECISION NOT NULL,
    fat        DOUBLE PRECISION NOT NULL,
    carbs      DOUBLE PRECISION NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_entries_user_day ON entries (user_id, day);
CREATE TABLE IF NOT EXISTS benchmarks (
    id        BIGSERIAL PRIMARY KEY,
    user_id   BIGINT NOT NULL,
    model     TEXT NOT NULL,
    true_kcal DOUBLE PRECISION NOT NULL,
    pred_kcal DOUBLE PRECISION NOT NULL,
    latency   DOUBLE PRECISION NOT NULL,
    cost      DOUBLE PRECISION NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    user_id BIGINT NOT NULL,
    day     DATE NOT NULL,
    count   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
"""


def _d(day: str) -> date:
    return date.fromisoformat(day)


def _affected(status: str) -> int:
    """'DELETE 3' -> 3"""
    return int(status.split()[-1])


async def _init_conn(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec(
        "jsonb",
        encoder=lambda v: json.dumps(v, ensure_ascii=False),
        decoder=json.loads,
        schema="pg_catalog",
    )


class Database:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(
            self.dsn, min_size=1, max_size=5, init=_init_conn, command_timeout=30
        )
        async with self.pool.acquire() as conn:
            await conn.execute(SCHEMA)
            # старые разборы нужны только для кнопок под свежими сообщениями
            await conn.execute("DELETE FROM analyses WHERE created_at < now() - interval '30 days'")

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()

    @property
    def pool(self) -> asyncpg.Pool:
        assert self._pool is not None, "Database.connect() не вызван"
        return self._pool

    # --- пользователи ---
    async def ensure_user(self, user_id: int) -> None:
        await self.pool.execute(
            "INSERT INTO users (user_id) VALUES ($1) ON CONFLICT DO NOTHING", user_id
        )

    async def remember_username(self, user_id: int, username: str | None, full_name: str | None = None) -> None:
        """Запоминаем @username и имя, чтобы админ мог найти человека."""
        await self.pool.execute(
            "INSERT INTO users (user_id, username, full_name) VALUES ($1, $2, $3) "
            "ON CONFLICT (user_id) DO UPDATE SET username = EXCLUDED.username, "
            "full_name = COALESCE(EXCLUDED.full_name, users.full_name) "
            "WHERE users.username IS DISTINCT FROM EXCLUDED.username "
            "OR users.full_name IS DISTINCT FROM COALESCE(EXCLUDED.full_name, users.full_name)",
            user_id, username.lower() if username else None, (full_name or "").strip()[:80] or None,
        )

    async def find_user_by_username(self, username: str) -> int | None:
        return await self.pool.fetchval(
            "SELECT user_id FROM users WHERE username = $1", username.lstrip("@").lower())

    async def list_users(self, query: str | None = None, limit: int = 30):
        """Последние пользователи (или поиск по нику/имени/ID)."""
        cols = "user_id, username, full_name, source, premium_until, created_at"
        if query:
            q = query.strip().lstrip("@").lower()
            if q.isdigit():
                return await self.pool.fetch(
                    f"SELECT {cols} FROM users WHERE user_id = $1 ORDER BY created_at DESC LIMIT $2", int(q), limit)
            like = "%" + q.replace("\\", "").replace("%", "").replace("_", "\\_") + "%"
            return await self.pool.fetch(
                f"SELECT {cols} FROM users WHERE username LIKE $1 OR lower(full_name) LIKE $1 "
                "ORDER BY created_at DESC LIMIT $2", like, limit)
        return await self.pool.fetch(f"SELECT {cols} FROM users ORDER BY created_at DESC LIMIT $1", limit)

    async def set_source(self, user_id: int, tag: str) -> bool:
        """Запоминает рекламную ссылку, с которой пришёл новый человек (только если он ещё не пользовался ботом)."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("INSERT INTO users (user_id) VALUES ($1) ON CONFLICT DO NOTHING", user_id)
                u = await conn.fetchrow("SELECT source, referred_by FROM users WHERE user_id = $1 FOR UPDATE", user_id)
                if u["source"] is not None or u["referred_by"] is not None:
                    return False
                if await conn.fetchval("SELECT 1 FROM usage WHERE user_id = $1 LIMIT 1", user_id) or \
                        await conn.fetchval("SELECT 1 FROM payments WHERE user_id = $1 LIMIT 1", user_id):
                    return False
                await conn.execute("UPDATE users SET source = $2 WHERE user_id = $1", user_id, tag)
                return True

    async def create_campaign(self, tag: str, bonus_days: int) -> bool:
        return _affected(await self.pool.execute(
            "INSERT INTO campaigns (tag, bonus_days) VALUES ($1, $2) ON CONFLICT DO NOTHING", tag, bonus_days)) > 0

    async def get_campaign(self, tag: str):
        return await self.pool.fetchrow("SELECT * FROM campaigns WHERE tag = $1", tag)

    async def delete_campaign(self, tag: str) -> bool:
        return _affected(await self.pool.execute("DELETE FROM campaigns WHERE tag = $1", tag)) > 0

    async def campaign_stats(self):
        """По каждой рекламной ссылке: пришло / сделали разбор / купили Premium."""
        return await self.pool.fetch(
            "SELECT c.tag, c.bonus_days, c.created_at, "
            "count(u.user_id) AS came, "
            "count(u.user_id) FILTER (WHERE EXISTS (SELECT 1 FROM usage g WHERE g.user_id = u.user_id)) AS tried, "
            "count(u.user_id) FILTER (WHERE EXISTS (SELECT 1 FROM payments p WHERE p.user_id = u.user_id)) AS paid "
            "FROM campaigns c LEFT JOIN users u ON u.source = c.tag "
            "GROUP BY c.tag, c.bonus_days, c.created_at ORDER BY c.created_at DESC")

    async def ref_totals(self) -> tuple[int, int]:
        """(пришло по приглашениям, из них засчитано наград)."""
        r = await self.pool.fetchrow(
            "SELECT count(*) n, count(*) FILTER (WHERE ref_rewarded) ok FROM users WHERE referred_by IS NOT NULL")
        return r["n"], r["ok"]

    async def recent_payments(self, limit: int = 20):
        return await self.pool.fetch(
            "SELECT p.charge_id, p.user_id, p.plan, p.days, p.stars, p.created_at, u.username, u.full_name "
            "FROM payments p LEFT JOIN users u ON u.user_id = p.user_id ORDER BY p.created_at DESC LIMIT $1", limit)

    async def attach_referral(self, user_id: int, inviter_id: int) -> bool:
        """Привязывает нового человека к пригласившему. Только если он ещё не пользовался ботом."""
        if user_id == inviter_id:
            return False
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("INSERT INTO users (user_id) VALUES ($1) ON CONFLICT DO NOTHING", user_id)
                if not await conn.fetchval("SELECT 1 FROM users WHERE user_id = $1", inviter_id):
                    return False
                u = await conn.fetchrow("SELECT referred_by FROM users WHERE user_id = $1 FOR UPDATE", user_id)
                if u["referred_by"] is not None:
                    return False
                if await conn.fetchval("SELECT 1 FROM usage WHERE user_id = $1 LIMIT 1", user_id) or \
                        await conn.fetchval("SELECT 1 FROM payments WHERE user_id = $1 LIMIT 1", user_id):
                    return False
                await conn.execute("UPDATE users SET referred_by = $2 WHERE user_id = $1", user_id, inviter_id)
                return True

    async def claim_referral_reward(self, user_id: int, days: int, max_rewards: int) -> int | None:
        """Когда приглашённый сделал первый разбор — начисляет дни пригласившему. Возвращает его id."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                u = await conn.fetchrow(
                    "SELECT referred_by, ref_rewarded FROM users WHERE user_id = $1 FOR UPDATE", user_id)
                if not u or u["referred_by"] is None or u["ref_rewarded"]:
                    return None
                inviter = u["referred_by"]
                await conn.execute("UPDATE users SET ref_rewarded = TRUE WHERE user_id = $1", user_id)
                done = await conn.fetchval(
                    "SELECT count(*) FROM users WHERE referred_by = $1 AND ref_rewarded", inviter)
                if days <= 0 or done > max_rewards:  # done уже включает этого человека
                    return None
                await self._extend_premium(conn, inviter, days)
                return inviter

    async def ref_stats(self, inviter_id: int) -> tuple[int, int]:
        """(пришло по ссылке, из них сделали первый разбор)."""
        r = await self.pool.fetchrow(
            "SELECT count(*) n, count(*) FILTER (WHERE ref_rewarded) ok FROM users WHERE referred_by = $1", inviter_id)
        return int(r["n"]), int(r["ok"])

    async def create_gift(self, code: str, days: int, max_uses: int, admin_id: int) -> None:
        await self.pool.execute(
            "INSERT INTO gifts (code, days, max_uses, created_by) VALUES ($1, $2, $3, $4)",
            code, days, max_uses, admin_id)

    async def list_gifts(self) -> list[asyncpg.Record]:
        return await self.pool.fetch("SELECT * FROM gifts ORDER BY created_at DESC LIMIT 20")

    async def delete_gift(self, code: str) -> bool:
        return _affected(await self.pool.execute("DELETE FROM gifts WHERE code = $1", code)) > 0

    async def redeem_gift(self, code: str, user_id: int) -> tuple[str, datetime | None, int]:
        """('ok', до_какого_числа, дней) | ('not_found'|'used_up'|'already', None, 0)."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                g = await conn.fetchrow("SELECT * FROM gifts WHERE code = $1 FOR UPDATE", code)
                if not g:
                    return "not_found", None, 0
                if await conn.fetchval("SELECT 1 FROM gift_redemptions WHERE code = $1 AND user_id = $2", code, user_id):
                    return "already", None, 0
                if g["used"] >= g["max_uses"]:
                    return "used_up", None, 0
                await conn.execute("INSERT INTO gift_redemptions (code, user_id) VALUES ($1, $2)", code, user_id)
                await conn.execute("UPDATE gifts SET used = used + 1 WHERE code = $1", code)
                return "ok", await self._extend_premium(conn, user_id, g["days"]), g["days"]

    async def get_goal(self, user_id: int) -> int:
        val = await self.pool.fetchval("SELECT goal_kcal FROM users WHERE user_id = $1", user_id)
        return int(val) if val is not None else 2000

    async def set_goal(self, user_id: int, goal: int) -> None:
        await self.pool.execute(
            "INSERT INTO users (user_id, goal_kcal) VALUES ($1, $2) "
            "ON CONFLICT (user_id) DO UPDATE SET goal_kcal = EXCLUDED.goal_kcal",
            user_id, goal,
        )

    # --- лимиты ---
    async def get_usage(self, user_id: int, day: str) -> int:
        val = await self.pool.fetchval(
            "SELECT count FROM usage WHERE user_id = $1 AND day = $2", user_id, _d(day)
        )
        return int(val) if val is not None else 0

    async def add_usage(self, user_id: int, day: str) -> None:
        await self.pool.execute(
            "INSERT INTO usage (user_id, day, count) VALUES ($1, $2, 1) "
            "ON CONFLICT (user_id, day) DO UPDATE SET count = usage.count + 1",
            user_id, _d(day),
        )

    # --- разборы (то, что видно под сообщением с кнопками) ---
    async def save_analysis(self, user_id: int, file_id: str | None, data: dict) -> int:
        return int(await self.pool.fetchval(
            "INSERT INTO analyses (user_id, file_id, data) VALUES ($1, $2, $3) RETURNING id",
            user_id, file_id, data,
        ))

    async def get_analysis(self, user_id: int, analysis_id: int) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            "SELECT id, file_id, saved, data FROM analyses WHERE id = $1 AND user_id = $2",
            analysis_id, user_id,
        )
        if not row:
            return None
        return {"id": row["id"], "file_id": row["file_id"], "saved": row["saved"], "data": row["data"]}

    async def update_analysis(self, analysis_id: int, data: dict) -> None:
        await self.pool.execute("UPDATE analyses SET data = $1 WHERE id = $2", data, analysis_id)

    async def delete_analysis(self, user_id: int, analysis_id: int) -> None:
        await self.pool.execute(
            "DELETE FROM analyses WHERE id = $1 AND user_id = $2", analysis_id, user_id
        )

    # --- дневник ---
    async def add_entry_from_analysis(self, user_id: int, analysis_id: int, day: str) -> bool:
        """Атомарно переносит разбор в дневник. False, если уже добавлен или не найден."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                data = await conn.fetchval(
                    "UPDATE analyses SET saved = TRUE "
                    "WHERE id = $1 AND user_id = $2 AND saved = FALSE RETURNING data",
                    analysis_id, user_id,
                )
                if data is None:
                    return False
                t = data["total"]
                await conn.execute(
                    "INSERT INTO entries (user_id, day, dish, grams, kcal, protein, fat, carbs) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
                    user_id, _d(day), data["dish"],
                    t["grams"], t["kcal"], t["protein"], t["fat"], t["carbs"],
                )
        return True

    async def add_entry(
        self, user_id: int, day: str, dish: str, grams: float,
        kcal: float, protein: float, fat: float, carbs: float,
    ) -> None:
        await self.pool.execute(
            "INSERT INTO entries (user_id, day, dish, grams, kcal, protein, fat, carbs) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            user_id, _d(day), dish, grams, kcal, protein, fat, carbs,
        )

    async def day_entries(self, user_id: int, day: str) -> list[asyncpg.Record]:
        return list(await self.pool.fetch(
            "SELECT * FROM entries WHERE user_id = $1 AND day = $2 ORDER BY id", user_id, _d(day)
        ))

    async def delete_last_entry(self, user_id: int, day: str) -> bool:
        status = await self.pool.execute(
            "DELETE FROM entries WHERE id = "
            "(SELECT MAX(id) FROM entries WHERE user_id = $1 AND day = $2)",
            user_id, _d(day),
        )
        return _affected(status) > 0

    async def clear_day(self, user_id: int, day: str) -> int:
        status = await self.pool.execute(
            "DELETE FROM entries WHERE user_id = $1 AND day = $2", user_id, _d(day)
        )
        return _affected(status)

    async def kcal_by_days(self, user_id: int, days: list[str]) -> dict[str, float]:
        rows = await self.pool.fetch(
            "SELECT day, SUM(kcal) AS kcal FROM entries "
            "WHERE user_id = $1 AND day = ANY($2::date[]) GROUP BY day",
            user_id, [_d(d) for d in days],
        )
        return {r["day"].isoformat(): float(r["kcal"]) for r in rows}

    # --- сравнение моделей (/compare) ---
    async def add_benchmark(
        self, user_id: int, model: str, true_kcal: float, pred_kcal: float, latency: float, cost: float
    ) -> None:
        await self.pool.execute(
            "INSERT INTO benchmarks (user_id, model, true_kcal, pred_kcal, latency, cost) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
            user_id, model, true_kcal, pred_kcal, latency, cost,
        )

    async def bench_stats(self, user_id: int) -> list[asyncpg.Record]:
        return list(await self.pool.fetch(
            "SELECT model, COUNT(*) AS n, "
            "AVG(ABS(pred_kcal - true_kcal) / true_kcal) * 100 AS mape, "
            "AVG(ABS(pred_kcal - true_kcal)) AS mae, "
            "AVG((pred_kcal - true_kcal) / true_kcal) * 100 AS bias, "
            "AVG((ABS(pred_kcal - true_kcal) / true_kcal <= 0.2)::int) * 100 AS within20, "
            "AVG(cost) AS cost, AVG(latency) AS latency "
            "FROM benchmarks WHERE user_id = $1 AND true_kcal > 0 "
            "GROUP BY model ORDER BY mape",
            user_id,
        ))

    async def clear_benchmarks(self, user_id: int) -> int:
        status = await self.pool.execute("DELETE FROM benchmarks WHERE user_id = $1", user_id)
        return _affected(status)

    # --- Premium ---
    async def get_premium_until(self, user_id: int) -> datetime | None:
        """Дата окончания Premium или None, если подписки нет / она истекла."""
        val = await self.pool.fetchval("SELECT premium_until FROM users WHERE user_id = $1", user_id)
        return val if val and val > datetime.now(timezone.utc) else None

    # Срок считаем в часах: «дни» в Postgres календарные и зависят от часового пояса сервера (переход на зимнее время).
    async def _extend_premium(self, conn: asyncpg.Connection, user_id: int, days: int) -> datetime:
        return await conn.fetchval(
            "INSERT INTO users (user_id, premium_until) VALUES ($1, now() + make_interval(hours => $2::int * 24)) "
            "ON CONFLICT (user_id) DO UPDATE SET premium_until = "
            "GREATEST(COALESCE(users.premium_until, now()), now()) + make_interval(hours => $2::int * 24) "
            "RETURNING premium_until",
            user_id, days,
        )

    async def add_payment(
        self, user_id: int, plan: str, days: int, stars: int, charge_id: str
    ) -> datetime | None:
        """Записывает оплату и продлевает Premium. None, если этот платёж уже учтён (повторная доставка)."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                inserted = await conn.fetchval(
                    "INSERT INTO payments (user_id, plan, days, stars, charge_id) "
                    "VALUES ($1, $2, $3, $4, $5) ON CONFLICT (charge_id) DO NOTHING RETURNING id",
                    user_id, plan, days, stars, charge_id,
                )
                if inserted is None:
                    return None
                return await self._extend_premium(conn, user_id, days)

    async def grant_premium(self, user_id: int, days: int) -> datetime:
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                return await self._extend_premium(conn, user_id, days)

    async def revoke_premium(self, user_id: int, days: int | None = None) -> datetime | None:
        """Снимает Premium целиком (days=None) или убавляет дни. Возвращает новую дату окончания или None."""
        if days is None:
            await self.pool.execute("UPDATE users SET premium_until = NULL WHERE user_id = $1", user_id)
            return None
        return await self.pool.fetchval(
            "UPDATE users SET premium_until = CASE WHEN premium_until - make_interval(hours => $2::int * 24) > now() "
            "THEN premium_until - make_interval(hours => $2::int * 24) END "
            "WHERE user_id = $1 RETURNING premium_until", user_id, days)

    async def get_payment(self, charge_id: str) -> asyncpg.Record | None:
        return await self.pool.fetchrow("SELECT * FROM payments WHERE charge_id = $1", charge_id)

    async def revoke_payment(self, charge_id: str) -> bool:
        """После возврата звёзд: удаляет платёж и снимает купленные дни."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "DELETE FROM payments WHERE charge_id = $1 RETURNING user_id, days", charge_id
                )
                if not row:
                    return False
                await conn.execute(
                    "UPDATE users SET premium_until = GREATEST(now(), premium_until - make_interval(hours => $2::int * 24)) "
                    "WHERE user_id = $1",
                    row["user_id"], row["days"],
                )
                return True

    # --- настройки (цены Premium, правятся админом в боте) ---
    async def stats(self, tz: str, days: int = 14) -> dict[str, Any]:
        """Сводка для админа. Разборы считаем по usage (таблица analyses чистится через 30 дней)."""
        p = self.pool
        today = await p.fetchval("SELECT (now() AT TIME ZONE $1)::date", tz)
        one = lambda q, *a: p.fetchrow(q, *a)
        users = await one(
            "SELECT count(*) total, "
            "count(*) FILTER (WHERE created_at > now() - interval '24 hours') d1, "
            "count(*) FILTER (WHERE created_at > now() - interval '7 days') d7, "
            "count(*) FILTER (WHERE premium_until > now()) premium FROM users")
        use = await one(
            "SELECT coalesce(sum(count) FILTER (WHERE day = $1), 0) a_today, "
            "coalesce(sum(count) FILTER (WHERE day > $1 - 7), 0) a_7, "
            "coalesce(sum(count) FILTER (WHERE day > $1 - 30), 0) a_30, "
            "count(DISTINCT user_id) FILTER (WHERE day = $1) u_today, "
            "count(DISTINCT user_id) FILTER (WHERE day > $1 - 7) u_7, "
            "count(DISTINCT user_id) FILTER (WHERE day > $1 - 30) u_30 FROM usage", today)
        pay = await one(
            "SELECT count(*) n, coalesce(sum(stars), 0) stars, "
            "coalesce(sum(stars) FILTER (WHERE created_at > now() - interval '7 days'), 0) stars_7, "
            "coalesce(sum(stars) FILTER (WHERE created_at > now() - interval '30 days'), 0) stars_30, "
            "count(*) FILTER (WHERE created_at > now() - interval '30 days') n_30 FROM payments")
        plans = await p.fetch("SELECT plan, count(*) n, sum(stars) stars FROM payments GROUP BY plan ORDER BY n DESC")
        series = await p.fetch(
            "SELECT g::date AS day, "
            "coalesce((SELECT sum(count) FROM usage u WHERE u.day = g::date), 0) AS analyses, "
            "(SELECT count(DISTINCT user_id) FROM usage u WHERE u.day = g::date) AS active, "
            "(SELECT count(*) FROM users s WHERE (s.created_at AT TIME ZONE $1)::date = g::date) AS new_users, "
            "coalesce((SELECT sum(stars) FROM payments y WHERE (y.created_at AT TIME ZONE $1)::date = g::date), 0) AS stars "
            "FROM generate_series($2::date - ($3::int - 1), $2::date, interval '1 day') g ORDER BY 1",
            tz, today, days)
        return {
            "users": dict(users), "usage": {k: int(v) for k, v in dict(use).items()},
            "payments": {k: int(v) for k, v in dict(pay).items()},
            "plans": [{"plan": r["plan"], "n": int(r["n"]), "stars": int(r["stars"])} for r in plans],
            "series": [{"day": r["day"].isoformat(), **{k: int(r[k]) for k in ("analyses", "active", "new_users", "stars")}}
                       for r in series],
        }

    async def get_setting(self, key: str) -> str | None:
        return await self.pool.fetchval("SELECT value FROM settings WHERE key = $1", key)

    async def set_setting(self, key: str, value: str) -> None:
        await self.pool.execute(
            "INSERT INTO settings (key, value) VALUES ($1, $2) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", key, value,
        )

    async def delete_setting(self, key: str) -> None:
        await self.pool.execute("DELETE FROM settings WHERE key = $1", key)

    async def get_prices(self) -> dict[str, int]:
        rows = await self.pool.fetch("SELECT key, value FROM settings WHERE key LIKE 'price:%'")
        return {r["key"].split(":", 1)[1]: int(r["value"]) for r in rows}

    async def set_price(self, plan_id: str, stars: int) -> None:
        await self.pool.execute(
            "INSERT INTO settings (key, value) VALUES ($1, $2) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            f"price:{plan_id}", str(stars),
        )

    async def reset_prices(self) -> None:
        await self.pool.execute("DELETE FROM settings WHERE key LIKE 'price:%'")
