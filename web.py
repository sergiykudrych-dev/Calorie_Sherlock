"""Админ-панель как мини-приложение Telegram: страница + защищённый API.

Доступ проверяется по initData (подпись Telegram), и только для ADMIN_IDS.
Все действия админа (Premium людям, цены, тексты, ссылки, реклама, возвраты) — в ACTIONS.
"""
from __future__ import annotations

import hashlib
import hmac
import html as htmllib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web

from adminauth import verify_admin_token
from config import Config
from common import REF_DEFAULT_FRIEND, REF_DEFAULT_INVITER, REF_MAX_REWARDS, ref_days, ref_max
from db import Database
from payments import DEFAULT_FOOTER, MAX_TEXT, default_intro, fmt_date, load_plans, make_gift_link
from premium import MAX_STARS, MIN_STARS, default_plan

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


class ApiError(Exception):
    """Понятная админу ошибка (уходит в тост мини-приложения)."""


@dataclass
class Ctx:
    cfg: Config
    db: Database
    bot: object  # aiogram.Bot | None в тестах
    admin_id: int


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _int(body: dict, key: str, lo: int, hi: int, label: str) -> int:
    v = body.get(key)
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        raise ApiError(f"{label}: нужно число") from None
    if not lo <= n <= hi:
        raise ApiError(f"{label}: от {lo} до {hi}")
    return n


_TAGS = re.compile(r"(</?(?:b|i|code)>)")


def clean_html(text: str) -> str:
    """Оставляет только <b>, <i>, <code>; остальные < > & экранирует, чтобы Telegram не отклонил сообщение."""
    parts = _TAGS.split(text)
    return "".join(p if i % 2 else htmllib.escape(htmllib.unescape(p), quote=False) for i, p in enumerate(parts))


def _user_row(r, now) -> dict:
    prem = r["premium_until"]
    return {"id": r["user_id"], "username": r["username"], "name": r["full_name"], "source": r["source"],
            "premium_until": _iso(prem) if prem and prem > now else None, "created": _iso(r["created_at"])}


async def a_stats(c: Ctx, b: dict):
    return await c.db.stats(c.cfg.timezone)


async def a_users(c: Ctx, b: dict):
    now = datetime.now(timezone.utc)
    q = str(b.get("q", "")).strip()[:64]
    rows = await c.db.list_users(q or None)
    return {"users": [_user_row(r, now) for r in rows]}


async def a_grant(c: Ctx, b: dict):
    uid = _int(b, "id", 1, 10**13, "ID")
    days = _int(b, "days", 1, 3650, "Дней")
    until = await c.db.grant_premium(uid, days)
    notified = False
    if c.bot is not None:
        try:
            await c.bot.send_message(
                uid, f"🎁 Тебе подарили Premium на {days} дн.! Активен до <b>{fmt_date(until, c.cfg.timezone)}</b>. "
                     f"Рецепты и {c.cfg.premium_daily_limit} разборов в день уже доступны.")
            notified = True
        except Exception:  # noqa: BLE001 — человек мог не запускать бота
            log.info("Не удалось сообщить %s о подарке", uid)
    return {"until": _iso(until), "notified": notified}


async def a_revoke(c: Ctx, b: dict):
    uid = _int(b, "id", 1, 10**13, "ID")
    days = _int(b, "days", 1, 3650, "Дней") if b.get("days") not in (None, "", 0) else None
    if await c.db.get_premium_until(uid) is None:
        raise ApiError("У этого человека и так нет Premium")
    until = await c.db.revoke_premium(uid, days)
    return {"until": _iso(until)}


async def a_prices(c: Ctx, b: dict):
    plans = await load_plans(c.db)
    return {"min": MIN_STARS, "max": MAX_STARS,
            "plans": [{"id": p.id, "title": p.title, "days": p.days, "stars": p.stars,
                       "default": default_plan(p.id).stars} for p in plans]}


async def a_price_set(c: Ctx, b: dict):
    if default_plan(str(b.get("plan"))) is None:
        raise ApiError("Нет такого тарифа")
    await c.db.set_price(str(b["plan"]), _int(b, "stars", MIN_STARS, MAX_STARS, "Цена"))
    return await a_prices(c, b)


async def a_prices_reset(c: Ctx, b: dict):
    await c.db.reset_prices()
    return await a_prices(c, b)


async def a_texts(c: Ctx, b: dict):
    intro, footer = await c.db.get_setting("text:intro"), await c.db.get_setting("text:footer")
    return {"intro": intro or default_intro(c.cfg), "footer": footer or DEFAULT_FOOTER,
            "custom": {"intro": intro is not None, "footer": footer is not None}, "max": MAX_TEXT}


async def a_text_set(c: Ctx, b: dict):
    part = str(b.get("part"))
    if part not in ("intro", "footer"):
        raise ApiError("Нет такого текста")
    text = str(b.get("text", "")).strip()
    if not text:
        raise ApiError("Текст пустой")
    text = clean_html(text)
    if len(text) > MAX_TEXT:
        raise ApiError(f"Слишком длинно: максимум {MAX_TEXT} знаков")
    default = default_intro(c.cfg) if part == "intro" else DEFAULT_FOOTER
    if text == default:
        await c.db.delete_setting(f"text:{part}")
    else:
        await c.db.set_setting(f"text:{part}", text)
    return await a_texts(c, b)


async def a_texts_reset(c: Ctx, b: dict):
    await c.db.delete_setting("text:intro")
    await c.db.delete_setting("text:footer")
    return await a_texts(c, b)


async def _bot_name(c: Ctx) -> str:
    return (await c.bot.me()).username if c.bot is not None else "bot"


async def a_gifts(c: Ctx, b: dict):
    me = await _bot_name(c)
    return {"gifts": [{"code": r["code"], "days": r["days"], "max": r["max_uses"], "used": r["used"],
                       "link": f"https://t.me/{me}?start=gift_{r['code']}", "created": _iso(r["created_at"])}
                      for r in await c.db.list_gifts()]}


async def a_gift_create(c: Ctx, b: dict):
    days = _int(b, "days", 1, 3650, "Дней")
    uses = _int(b, "uses", 1, 1000, "Мест")
    link = await make_gift_link(c.bot, c.db, c.admin_id, days, uses)
    return {"link": link, **await a_gifts(c, b)}


async def a_gift_delete(c: Ctx, b: dict):
    if not await c.db.delete_gift(str(b.get("code", ""))):
        raise ApiError("Такой ссылки нет")
    return await a_gifts(c, b)


async def a_ref(c: Ctx, b: dict):
    friend, inviter = await ref_days(c.db)
    came, rewarded = await c.db.ref_totals()
    return {"friend": friend, "inviter": inviter, "max": await ref_max(c.db), "came": came, "rewarded": rewarded,
            "defaults": [REF_DEFAULT_FRIEND, REF_DEFAULT_INVITER, REF_MAX_REWARDS]}


async def a_ref_set(c: Ctx, b: dict):
    friend = _int(b, "friend", 0, 365, "Дней другу")
    inviter = _int(b, "inviter", 0, 365, "Дней пригласившему")
    mx = _int(b, "max", 1, 1000, "Сколько друзей")
    await c.db.set_setting("ref:friend", str(friend))
    await c.db.set_setting("ref:inviter", str(inviter))
    await c.db.set_setting("ref:max", str(mx))
    return await a_ref(c, b)


async def a_ads(c: Ctx, b: dict):
    me = await _bot_name(c)
    return {"ads": [{"tag": r["tag"], "bonus": r["bonus_days"], "came": r["came"], "tried": r["tried"],
                     "paid": r["paid"], "link": f"https://t.me/{me}?start=ad_{r['tag']}"}
                    for r in await c.db.campaign_stats()]}


async def a_ad_create(c: Ctx, b: dict):
    tag = re.sub(r"[^a-z0-9]", "", str(b.get("tag", "")).lower())[:24]
    if not tag:
        raise ApiError("Название: латиница и цифры, например tiktok1")
    bonus = _int(b, "bonus", 0, 365, "Бонус-дней") if b.get("bonus") not in (None, "") else 0
    if not await c.db.create_campaign(tag, bonus):
        raise ApiError("Ссылка с таким названием уже есть")
    return await a_ads(c, b)


async def a_ad_delete(c: Ctx, b: dict):
    if not await c.db.delete_campaign(str(b.get("tag", ""))):
        raise ApiError("Такой ссылки нет")
    return await a_ads(c, b)


async def a_payments(c: Ctx, b: dict):
    return {"payments": [{"charge_id": r["charge_id"], "user_id": r["user_id"], "username": r["username"],
                          "name": r["full_name"], "plan": r["plan"], "days": r["days"], "stars": r["stars"],
                          "created": _iso(r["created_at"])} for r in await c.db.recent_payments()]}


async def a_refund(c: Ctx, b: dict):
    charge_id = str(b.get("charge_id", ""))
    row = await c.db.get_payment(charge_id)
    if not row:
        raise ApiError("Платёж не найден (возможно, уже возвращён)")
    try:
        await c.bot.refund_star_payment(user_id=row["user_id"], telegram_payment_charge_id=charge_id)
    except Exception as e:  # noqa: BLE001
        log.exception("Возврат не удался")
        raise ApiError(f"Telegram не вернул звёзды: {type(e).__name__}") from None
    await c.db.revoke_payment(charge_id)
    return await a_payments(c, b)


ACTIONS = {
    "stats": a_stats, "users": a_users, "grant": a_grant, "revoke": a_revoke,
    "prices": a_prices, "price_set": a_price_set, "prices_reset": a_prices_reset,
    "texts": a_texts, "text_set": a_text_set, "texts_reset": a_texts_reset,
    "gifts": a_gifts, "gift_create": a_gift_create, "gift_delete": a_gift_delete,
    "ref": a_ref, "ref_set": a_ref_set,
    "ads": a_ads, "ad_create": a_ad_create, "ad_delete": a_ad_delete,
    "payments": a_payments, "refund": a_refund,
}


def build_app(cfg: Config, db: Database, bot=None) -> web.Application:
    async def index(_: web.Request) -> web.Response:
        return web.Response(text=INDEX.read_text(encoding="utf-8"), content_type="text/html",
                            headers={"Cache-Control": "no-store"})

    async def api(request: web.Request) -> web.Response:
        handler = ACTIONS.get(request.match_info["action"])
        if handler is None:
            return web.json_response({"error": "unknown action"}, status=404)
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
        except Exception:  # noqa: BLE001
            return web.json_response({"error": "bad request"}, status=400)
        user = verify_init_data(str(body.get("initData", "")), cfg.bot_token)
        admin_id = user.get("id") if user else (verify_admin_token(str(body.get("token", "")), cfg.bot_token)
                                                 if body.get("token") else None)
        if admin_id is None or admin_id not in cfg.admin_ids:
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            result = await handler(Ctx(cfg, db, bot, admin_id), body)
        except ApiError as e:
            return web.json_response({"error": str(e)}, status=400)
        except Exception:  # noqa: BLE001
            log.exception("Ошибка в /api/%s", request.match_info["action"])
            return web.json_response({"error": "Ошибка сервера, попробуй ещё раз"}, status=500)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_post("/api/{action}", api)
    app.router.add_get("/health", lambda _: web.Response(text="ok"))
    return app


async def start_web(cfg: Config, db: Database, bot=None) -> web.AppRunner | None:
    runner = web.AppRunner(build_app(cfg, db, bot))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", cfg.web_port).start()
    log.info("Веб-сервер слушает порт %s, адрес мини-приложения: %s", cfg.web_port, cfg.web_url or "не задан")
    return runner
