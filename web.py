"""Мини-приложение Telegram со статистикой для админов: страница + защищённый API.

Доступ проверяется по initData (подпись Telegram), и только для ADMIN_IDS.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web

from config import Config
from db import Database

log = logging.getLogger("sherlock.web")
INDEX = Path(__file__).parent / "webapp" / "index.html"
MAX_AGE = 24 * 3600


def verify_init_data(init_data: str, bot_token: str, max_age: int = MAX_AGE) -> dict | None:
    """Возвращает данные пользователя, если подпись Telegram верна и не устарела."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    got = pairs.pop("hash", None)
    if not got:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got):
        return None
    try:
        if time.time() - int(pairs.get("auth_date", "0")) > max_age:
            return None
        return json.loads(pairs["user"])
    except (ValueError, KeyError):
        return None


def build_app(cfg: Config, db: Database) -> web.Application:
    async def index(_: web.Request) -> web.Response:
        return web.Response(text=INDEX.read_text(encoding="utf-8"), content_type="text/html",
                            headers={"Cache-Control": "no-store"})

    async def stats(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            init_data = str(body.get("initData", ""))
        except Exception:  # noqa: BLE001
            return web.json_response({"error": "bad request"}, status=400)
        user = verify_init_data(init_data, cfg.bot_token)
        if not user or user.get("id") not in cfg.admin_ids:
            return web.json_response({"error": "forbidden"}, status=403)
        return web.json_response(await db.stats(cfg.timezone), headers={"Cache-Control": "no-store"})

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_post("/api/stats", stats)
    app.router.add_get("/health", lambda _: web.Response(text="ok"))
    return app


async def start_web(cfg: Config, db: Database) -> web.AppRunner | None:
    if not cfg.web_url or not cfg.web_port:
        return None
    runner = web.AppRunner(build_app(cfg, db))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", cfg.web_port).start()
    log.info("Мини-приложение: %s (порт %s)", cfg.web_url, cfg.web_port)
    return runner
