"""Общие помощники для обработчиков: скачивание фото, лимиты, права на сильную модель, ошибки."""
from __future__ import annotations

import asyncio
import io
import logging

from aiogram import Bot
from aiogram.types import Message

from ai import compress_image
from config import Config, today_str
from db import Database
from formatting import esc
from keyboards import premium_prompt_kb

log = logging.getLogger("sherlock.common")


async def download_compressed(bot: Bot, file_id: str, max_side: int) -> bytes:
    tg_file = await bot.get_file(file_id)
    buf = io.BytesIO()
    await bot.download_file(tg_file.file_path, destination=buf)
    return await asyncio.to_thread(compress_image, buf.getvalue(), max_side)


async def check_limit(message: Message, cfg: Config, db: Database, user_id: int) -> bool:
    if user_id in cfg.admin_ids:
        return True
    premium = await db.get_premium_until(user_id)
    limit = cfg.premium_daily_limit if premium else cfg.daily_limit
    used = await db.get_usage(user_id, today_str(cfg.timezone))
    if used >= limit:
        if premium:
            await message.answer(f"⛔ На сегодня лимит исчерпан ({limit} разборов). Завтра продолжим!")
        else:
            await message.answer(
                f"⛔ Бесплатный лимит на сегодня исчерпан ({limit} разборов).\n"
                f"⭐ С Premium — {cfg.premium_daily_limit} в день.",
                reply_markup=premium_prompt_kb(),
            )
        return False
    return True


async def is_premium(cfg: Config, db: Database, user_id: int) -> bool:
    return user_id in cfg.admin_ids or await db.get_premium_until(user_id) is not None


async def require_premium(message: Message, cfg: Config, db: Database, user_id: int) -> bool:
    """«Рецепт» — функция только для Premium. Бесплатным показываем предложение купить."""
    if await is_premium(cfg, db, user_id):
        return True
    await message.answer(
        "🍳 Расчёт рецептов доступен только в Premium.\n"
        "Бот посчитает всё блюдо, калории на 100 г готового и ужарку.",
        reply_markup=premium_prompt_kb(),
    )
    return False


async def can_escalate(cfg: Config, db: Database, user_id: int) -> bool:
    """Можно ли при низкой уверенности повторить запрос на сильной модели (ESCALATION_MODE)."""
    if cfg.escalation_mode == "off" or not cfg.escalation_model:
        return False
    if cfg.escalation_mode == "all":
        return True
    return user_id in cfg.admin_ids or await db.get_premium_until(user_id) is not None


ERROR_HINTS = {
    "AuthenticationError": "неверный ключ ANTHROPIC_API_KEY",
    "PermissionDeniedError": "у ключа нет доступа к модели",
    "NotFoundError": "модель не найдена — проверь AI_MODEL",
    "RateLimitError": "слишком много запросов, подожди минуту",
    "BadRequestError": "запрос отклонён (часто — нет баланса на аккаунте Anthropic)",
    "ValueError": "модель вернула ответ в неожиданном формате",
    "JSONDecodeError": "модель вернула ответ в неожиданном формате",
}


def explain_error(e: Exception) -> str:
    name = type(e).__name__
    return f"<i>Код: {esc(name)} — {ERROR_HINTS.get(name, 'см. логи')}</i>"


# ---------------------------------------------------------------- реферальная программа

REF_DEFAULT_FRIEND = 3     # дней Premium тому, кто пришёл по ссылке
REF_DEFAULT_INVITER = 3    # дней Premium пригласившему (после первого разбора друга)
REF_MAX_REWARDS = 10       # потолок наград на одного пригласившего (меняется командой /refset)


async def ref_days(db: Database) -> tuple[int, int]:
    """(дней другу, дней пригласившему). 0 у обоих — программа выключена."""
    f = await db.get_setting("ref:friend")
    i = await db.get_setting("ref:inviter")
    return (int(f) if f is not None else REF_DEFAULT_FRIEND, int(i) if i is not None else REF_DEFAULT_INVITER)


async def ref_max(db: Database) -> int:
    v = await db.get_setting("ref:max")
    return int(v) if v is not None else REF_MAX_REWARDS


async def reward_referrer(bot: Bot, db: Database, cfg: Config, user_id: int) -> None:
    """Вызывать после каждого засчитанного разбора: при первом — начислит награду пригласившему."""
    try:
        _, inviter_days = await ref_days(db)
        inviter = await db.claim_referral_reward(user_id, inviter_days, await ref_max(db))
        if inviter:
            await bot.send_message(
                inviter, f"🎉 Твой друг попробовал бота — тебе <b>+{inviter_days} дн. Premium</b>! "
                         "Приглашай ещё: /invite")
    except Exception:  # noqa: BLE001 — награда не должна ломать разбор
        log.exception("Реферальная награда не начислена")
