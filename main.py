"""Calorie Sherlock — Telegram-бот: фото еды -> калории и БЖУ."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, CallbackQuery, InaccessibleMessage, Message
from aiogram.utils.chat_action import ChatActionSender

from ai import AIClient, scale_to_weight
from config import Config, load_config, today_str
from common import can_escalate, check_limit, download_compressed, explain_error, is_premium, reward_referrer
from db import Database
from nutrition import ACTIVITY_LEVELS, parse_number, targets
from payments import router as payments_router
from recipe import looks_like_recipe
from web import start_web
from recipes import router as recipes_router, run_recipe
from referrals import gift_button, router as referrals_router
from formatting import (
    HELP, WELCOME, format_bench_stats, format_compare, format_result,
    format_today, format_week, last_days,
)
from keyboards import (
    BTN_GOAL, BTN_HELP, BTN_PHOTO, BTN_TODAY,
    activity_kb, calc_result_kb, confirm_clear_kb, goal_kb, main_menu, result_kb, sex_kb, today_kb,
)

log = logging.getLogger("sherlock")
router = Router()


class Flow(StatesGroup):
    weight = State()
    fix = State()
    goal = State()
    calc_age = State()
    calc_weight = State()
    calc_height = State()


# ---------------------------------------------------------------- доступ

class AccessMiddleware(BaseMiddleware):
    """Если задан ALLOWED_IDS — бот отвечает только перечисленным пользователям."""

    def __init__(self, allowed: frozenset[int]):
        self.allowed = allowed

    async def __call__(self, handler: Callable[[Any, dict], Awaitable[Any]], event: Any, data: dict):
        user = data.get("event_from_user")
        if isinstance(event, Message) and user and not user.is_bot and data.get("db"):
            try:
                await data["db"].remember_username(user.id, user.username, user.full_name)
            except Exception:  # noqa: BLE001 — ник нужен только для удобства админа
                log.exception("Не удалось сохранить username")
        if self.allowed and user and user.id not in self.allowed:
            if isinstance(event, Message):
                await event.answer("🔒 Бот пока в закрытом тестировании.")
            elif isinstance(event, CallbackQuery):
                await event.answer("🔒 Бот пока в закрытом тестировании.", show_alert=True)
            return None
        return await handler(event, data)


class StaleCallbackMiddleware(BaseMiddleware):
    """Кнопка под сообщением старше 48 часов приходит без самого сообщения — отвечать на неё нечем."""

    async def __call__(self, handler: Callable[[Any, dict], Awaitable[Any]], event: Any, data: dict):
        if isinstance(event, CallbackQuery) and (
            event.message is None or isinstance(event.message, InaccessibleMessage)
        ):
            await event.answer("Сообщение устарело. Начни заново: /start", show_alert=True)
            return None
        return await handler(event, data)


# ---------------------------------------------------------------- утилиты

async def safe_edit(message: Message, text: str, reply_markup=None) -> None:
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise


async def analyze_and_reply(
    message: Message, *, cfg: Config, db: Database, ai: AIClient,
    user_id: int, file_id: str | None, image: bytes | None, text: str | None,
) -> None:
    status = await message.answer("🔎 Расследую вашу тарелку…")
    allow = await can_escalate(cfg, db, user_id)
    try:
        async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
            result = await ai.analyze(image=image, text=text, allow_escalation=allow)
    except Exception as e:
        log.exception("Ошибка анализа")
        await status.edit_text(
            "😵 Не получилось разобрать блюдо. Попробуй ещё раз чуть позже.\n" + explain_error(e)
        )
        return

    await db.add_usage(user_id, today_str(cfg.timezone))
    await reward_referrer(message.bot, db, cfg, user_id)
    if not result["is_food"]:
        await status.edit_text(
            "🤔 Еды не вижу. Пришли фото блюда крупнее или опиши его словами."
        )
        return
    analysis_id = await db.save_analysis(user_id, file_id, result)
    await status.edit_text(format_result(result), reply_markup=result_kb(analysis_id, await gift_button(message.bot, db, user_id)))


async def render_today(db: Database, cfg: Config, user_id: int):
    entries = await db.day_entries(user_id, today_str(cfg.timezone))
    goal = await db.get_goal(user_id)
    return format_today(entries, goal), today_kb(bool(entries))


# ---------------------------------------------------------------- команды и меню

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    await db.ensure_user(message.from_user.id)
    await message.answer(WELCOME, reply_markup=main_menu(message.from_user.id in cfg.admin_ids))


@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_help(message: Message, state: FSMContext, cfg: Config) -> None:
    await state.clear()
    await message.answer(HELP, reply_markup=main_menu(message.from_user.id in cfg.admin_ids))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, cfg: Config) -> None:
    await state.clear()
    await message.answer("Ок, отменил.", reply_markup=main_menu(message.from_user.id in cfg.admin_ids))


@router.message(F.text == BTN_PHOTO)
async def btn_photo(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("📸 Присылай фото еды — можно с подписью («без соуса», «большая порция»).")


@router.message(Command("today"))
@router.message(F.text == BTN_TODAY)
async def cmd_today(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    await db.ensure_user(message.from_user.id)
    text, kb = await render_today(db, cfg, message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(Command("week"))
async def cmd_week(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    days = last_days(today_str(cfg.timezone))
    by_day = await db.kcal_by_days(message.from_user.id, days)
    goal = await db.get_goal(message.from_user.id)
    await message.answer(format_week(days, by_day, goal))


@router.message(Command("goal"))
@router.message(F.text == BTN_GOAL)
async def cmd_goal(message: Message, state: FSMContext, db: Database, command: CommandObject | None = None) -> None:
    await state.clear()
    uid = message.from_user.id
    await db.ensure_user(uid)
    if command and command.args and command.args.strip().isdigit():
        goal = int(command.args.strip())
        if 800 <= goal <= 6000:
            await db.set_goal(uid, goal)
            await message.answer(f"🎯 Цель установлена: <b>{goal} ккал</b> в день.")
            return
        await message.answer("Укажи цель от 800 до 6000 ккал.")
        return
    current = await db.get_goal(uid)
    await message.answer(
        f"🎯 Текущая цель: <b>{current} ккал</b> в день.\nВыбери новую:", reply_markup=goal_kb()
    )


# ---------------------------------------------------------------- inline-кнопки

@router.callback_query(F.data.startswith("goal:"))
async def cb_goal(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    value = cb.data.split(":", 1)[1]
    if value == "custom":
        await state.set_state(Flow.goal)
        await cb.message.answer("Напиши цель числом, например 1900 (/cancel — отмена).")
        await cb.answer()
        return
    if value == "calc":
        await state.clear()
        await cb.message.answer("🧮 Посчитаю норму калорий. Отвечай на вопросы (/cancel — отмена).\n\n<b>Твой пол?</b>",
                                reply_markup=sex_kb())
        await cb.answer()
        return
    goal = int(value)
    await db.set_goal(cb.from_user.id, goal)
    await safe_edit(cb.message, f"🎯 Цель установлена: <b>{goal} ккал</b> в день.")
    await cb.answer("Готово")


@router.callback_query(F.data.in_({"calc:m", "calc:f"}))
async def cb_calc_sex(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(sex=cb.data[-1])
    await state.set_state(Flow.calc_age)
    await safe_edit(cb.message, "🧮 Пол: <b>" + ("мужской" if cb.data[-1] == "m" else "женский") + "</b>")
    await cb.message.answer("<b>Сколько тебе лет?</b> Например: 30")
    await cb.answer()


@router.message(Flow.calc_age, F.text, ~F.text.startswith("/"))
async def on_calc_age(message: Message, state: FSMContext) -> None:
    age = parse_number(message.text, 14, 100)
    if age is None:
        await message.answer("Напиши возраст числом от 14 до 100. /cancel — отмена.")
        return
    await state.update_data(age=int(age))
    await state.set_state(Flow.calc_weight)
    await message.answer("<b>Твой вес в кг?</b> Например: 72 или 72,5")


@router.message(Flow.calc_weight, F.text, ~F.text.startswith("/"))
async def on_calc_weight(message: Message, state: FSMContext) -> None:
    weight = parse_number(message.text, 30, 300)
    if weight is None:
        await message.answer("Напиши вес числом в кг, от 30 до 300. /cancel — отмена.")
        return
    await state.update_data(weight=weight)
    await state.set_state(Flow.calc_height)
    await message.answer("<b>Твой рост в см?</b> Например: 175")


@router.message(Flow.calc_height, F.text, ~F.text.startswith("/"))
async def on_calc_height(message: Message, state: FSMContext) -> None:
    height = parse_number(message.text, 120, 230)
    if height is None:
        await message.answer("Напиши рост числом в см, от 120 до 230. /cancel — отмена.")
        return
    await state.update_data(height=height)
    await state.set_state(None)   # дальше выбор кнопкой
    await message.answer("<b>Насколько ты активен?</b>", reply_markup=activity_kb())


@router.callback_query(F.data.startswith("act:"))
async def cb_calc_activity(cb: CallbackQuery, state: FSMContext) -> None:
    d = await state.get_data()
    idx = int(cb.data.split(":", 1)[1])
    if not all(k in d for k in ("sex", "age", "weight", "height")) or not 0 <= idx < len(ACTIVITY_LEVELS):
        await safe_edit(cb.message, "Расчёт устарел. Нажми «🎯 Цель» → «🧮 Рассчитать», чтобы начать заново.")
        await cb.answer()
        return
    await state.clear()
    label, factor = ACTIVITY_LEVELS[idx]
    t = targets(d["sex"], d["age"], d["weight"], d["height"], factor)
    await safe_edit(cb.message, f"🧮 Активность: <b>{label}</b>")
    await cb.message.answer(
        f"🧮 <b>Готово!</b>\n\n"
        f"Организм в покое тратит около <b>{t['bmr']} ккал</b>, "
        f"а с твоей активностью — около <b>{t['keep']} ккал</b> в день.\n\n"
        f"Выбери цель, и я её поставлю:",
        reply_markup=calc_result_kb(t),
    )
    await cb.message.answer("Это ориентир, не медицинская рекомендация.")
    await cb.answer()


@router.callback_query(F.data.startswith("add:"))
async def cb_add(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    analysis_id = int(cb.data.split(":", 1)[1])
    uid = cb.from_user.id
    added = await db.add_entry_from_analysis(uid, analysis_id, today_str(cfg.timezone))
    if not added:
        await cb.answer("Уже добавлено или разбор устарел", show_alert=True)
        return
    entries = await db.day_entries(uid, today_str(cfg.timezone))
    goal = await db.get_goal(uid)
    total = sum(e["kcal"] for e in entries)
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer(f"✅ Добавлено в дневник. Сегодня: <b>{total:.0f} / {goal} ккал</b>")
    await cb.answer()


@router.callback_query(F.data.startswith("x:"))
async def cb_cancel_analysis(cb: CallbackQuery, db: Database) -> None:
    await db.delete_analysis(cb.from_user.id, int(cb.data.split(":", 1)[1]))
    await cb.message.delete()
    await cb.answer("Удалено")


@router.callback_query(F.data.startswith("w:"))
async def cb_weight(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    analysis_id = int(cb.data.split(":", 1)[1])
    row = await db.get_analysis(cb.from_user.id, analysis_id)
    if not row or row["saved"]:
        await cb.answer("Разбор устарел", show_alert=True)
        return
    await state.set_state(Flow.weight)
    await state.update_data(analysis_id=analysis_id)
    await cb.message.answer("⚖️ Сколько граммов весит вся порция? Напиши число, например 280.")
    await cb.answer()


@router.callback_query(F.data.startswith("fx:"))
async def cb_fix(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    analysis_id = int(cb.data.split(":", 1)[1])
    row = await db.get_analysis(cb.from_user.id, analysis_id)
    if not row or row["saved"]:
        await cb.answer("Разбор устарел", show_alert=True)
        return
    await state.set_state(Flow.fix)
    await state.update_data(analysis_id=analysis_id)
    await cb.message.answer("✏️ Что это на самом деле? Опиши блюдо, например: «борщ со сметаной, 350 г».")
    await cb.answer()


@router.callback_query(F.data == "del_last")
async def cb_del_last(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    await db.delete_last_entry(cb.from_user.id, today_str(cfg.timezone))
    text, kb = await render_today(db, cfg, cb.from_user.id)
    await safe_edit(cb.message, text, kb)
    await cb.answer("Удалил последнюю запись")


@router.callback_query(F.data == "clear_ask")
async def cb_clear_ask(cb: CallbackQuery) -> None:
    await safe_edit(cb.message, "🧹 Удалить все записи за сегодня?", confirm_clear_kb())
    await cb.answer()


@router.callback_query(F.data == "clear_yes")
async def cb_clear_yes(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    await db.clear_day(cb.from_user.id, today_str(cfg.timezone))
    text, kb = await render_today(db, cfg, cb.from_user.id)
    await safe_edit(cb.message, text, kb)
    await cb.answer("День очищен")


@router.callback_query(F.data == "clear_no")
async def cb_clear_no(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    text, kb = await render_today(db, cfg, cb.from_user.id)
    await safe_edit(cb.message, text, kb)
    await cb.answer()


# ---------------------------------------------------------------- шаги диалога (FSM)

@router.message(Flow.weight, F.text)
async def on_weight(message: Message, state: FSMContext, db: Database) -> None:
    m = re.search(r"\d+(?:[.,]\d+)?", message.text)
    if not m:
        await message.answer("Нужно число в граммах, например 250. /cancel — отмена.")
        return
    grams = float(m.group().replace(",", "."))
    if not 5 <= grams <= 5000:
        await message.answer("Укажи вес от 5 до 5000 г.")
        return
    analysis_id = (await state.get_data())["analysis_id"]
    row = await db.get_analysis(message.from_user.id, analysis_id)
    await state.clear()
    if not row or row["saved"]:
        await message.answer("Разбор устарел — пришли фото ещё раз.")
        return
    scaled = scale_to_weight(row["data"], grams)
    await db.update_analysis(analysis_id, scaled)
    await message.answer(format_result(scaled), reply_markup=result_kb(
        analysis_id, await gift_button(message.bot, db, message.from_user.id)))


@router.message(Flow.fix, F.text)
async def on_fix(
    message: Message, state: FSMContext, bot: Bot, db: Database, cfg: Config, ai: AIClient
) -> None:
    uid = message.from_user.id
    analysis_id = (await state.get_data())["analysis_id"]
    row = await db.get_analysis(uid, analysis_id)
    await state.clear()
    if not row or row["saved"]:
        await message.answer("Разбор устарел — пришли фото ещё раз.")
        return
    if not await check_limit(message, cfg, db, uid):
        return
    hint = message.text.strip()[:300]
    image = None
    if row["file_id"]:
        try:
            image = await download_compressed(bot, row["file_id"], cfg.image_max_side)
        except Exception:
            log.exception("Не удалось скачать фото для исправления")
    if image is None:  # текстовый разбор: добавляем прежнее название для контекста
        hint = f"{row['data']['dish']}; уточнение: {hint}"
    await analyze_and_reply(
        message, cfg=cfg, db=db, ai=ai, user_id=uid,
        file_id=row["file_id"], image=image, text=hint,
    )


@router.message(Flow.goal, F.text)
async def on_goal_text(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    m = re.search(r"\d+", message.text)
    goal = int(m.group()) if m else 0
    if not 800 <= goal <= 6000:
        await message.answer("Укажи число от 800 до 6000. /cancel — отмена.")
        return
    await db.set_goal(message.from_user.id, goal)
    await state.clear()
    await message.answer(f"🎯 Цель установлена: <b>{goal} ккал</b> в день.", reply_markup=main_menu(message.from_user.id in cfg.admin_ids))


# ---------------------------------------------------------------- сравнение моделей (только админы)

ADMIN_ONLY = "Нет такой команды."


@router.message(F.photo, F.caption.startswith("/compare"))
async def on_compare(
    message: Message, state: FSMContext, bot: Bot, db: Database, cfg: Config, ai: AIClient
) -> None:
    """Фото с подписью «/compare 650»: прогоняет снимок через все модели и копит статистику."""
    await state.clear()
    uid = message.from_user.id
    if uid not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    m = re.search(r"\d+(?:[.,]\d+)?", message.caption)
    true_kcal = float(m.group().replace(",", ".")) if m else None
    status = await message.answer("🧪 Сравниваю модели…")
    try:
        image = await download_compressed(bot, message.photo[-1].file_id, cfg.image_max_side)
    except Exception:
        log.exception("compare: не удалось скачать фото")
        await status.edit_text("😕 Не смог открыть фото.")
        return
    models = list(cfg.compare_models)
    results = await ai.compare(models, image, None)
    if true_kcal:
        for model, r in zip(models, results):
            if not isinstance(r, Exception) and r["is_food"]:
                await db.add_benchmark(uid, model, true_kcal, r["total"]["kcal"], r["latency"], r["cost"])
    await status.edit_text(format_compare(true_kcal, models, results))


@router.message(Command("benchstats"))
async def cmd_benchstats(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    await message.answer(format_bench_stats(await db.bench_stats(message.from_user.id)))


@router.message(Command("benchreset"))
async def cmd_benchreset(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    n = await db.clear_benchmarks(message.from_user.id)
    await message.answer(f"🧹 Статистика сравнения очищена ({n} записей).")


# ---------------------------------------------------------------- фото и текст с едой

@router.message(F.photo)
async def on_photo(
    message: Message, state: FSMContext, bot: Bot, db: Database, cfg: Config, ai: AIClient
) -> None:
    await state.clear()
    uid = message.from_user.id
    await db.ensure_user(uid)
    if not await check_limit(message, cfg, db, uid):
        return
    photo = message.photo[-1]
    try:
        image = await download_compressed(bot, photo.file_id, cfg.image_max_side)
    except Exception:
        log.exception("Не удалось скачать фото")
        await message.answer("😕 Не смог открыть фото. Пришли его ещё раз.")
        return
    caption = (message.caption or "").strip()[:300] or None
    await analyze_and_reply(
        message, cfg=cfg, db=db, ai=ai, user_id=uid,
        file_id=photo.file_id, image=image, text=caption,
    )


@router.message(F.text, ~F.text.startswith("/"), StateFilter(None))
async def on_text(message: Message, db: Database, cfg: Config, ai: AIClient) -> None:
    text = message.text.strip()
    if len(text) < 3:
        await message.answer("Опиши блюдо подробнее или пришли фото 📸")
        return
    uid = message.from_user.id
    await db.ensure_user(uid)
    if not await check_limit(message, cfg, db, uid):
        return
    if looks_like_recipe(text) and await is_premium(cfg, db, uid):  # Premium: три и больше продуктов с граммами — это рецепт, а не одно блюдо
        await run_recipe(message, cfg=cfg, db=db, ai=ai, user_id=uid,
                         file_id=None, image=None, text=text[:3000])
        return
    await analyze_and_reply(
        message, cfg=cfg, db=db, ai=ai, user_id=uid,
        file_id=None, image=None, text=text[:500],
    )


@router.message()
async def on_other(message: Message) -> None:
    await message.answer("Пришли фото еды 📸 или опиши блюдо текстом.")


# ---------------------------------------------------------------- запуск

async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    db = Database(cfg.database_url)
    await db.connect()
    ai = AIClient(cfg)

    bot = Bot(token=cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage(), cfg=cfg, db=db, ai=ai)
    for r in (payments_router, referrals_router, recipes_router, router):
        r.message.outer_middleware(AccessMiddleware(cfg.allowed_ids))
        r.callback_query.outer_middleware(AccessMiddleware(cfg.allowed_ids))
        r.callback_query.outer_middleware(StaleCallbackMiddleware())
    # payments_router и recipes_router раньше основного: их кнопки и состояния не должны попадать в общие обработчики
    dp.include_router(payments_router)
    dp.include_router(referrals_router)
    dp.include_router(recipes_router)
    dp.include_router(router)

    await bot.set_my_commands([
        BotCommand(command="start", description="Начать"),
        BotCommand(command="today", description="Итог за сегодня"),
        BotCommand(command="week", description="Последние 7 дней"),
        BotCommand(command="recipe", description="Посчитать рецепт"),
        BotCommand(command="goal", description="Дневная цель по калориям"),
        BotCommand(command="premium", description="Premium за Telegram Stars"),
        BotCommand(command="invite", description="Пригласить друга и получить Premium"),
        BotCommand(command="help", description="Как пользоваться"),
    ])
    try:
        web_runner = await start_web(cfg, db, bot)
    except OSError:  # порт занят — бот должен работать и без мини-приложения
        log.exception("Не удалось запустить веб-сервер")
        web_runner = None
    await bot.delete_webhook(drop_pending_updates=True)
    log.info("Calorie Sherlock запущен (модель: %s)", cfg.model)
    try:
        await dp.start_polling(bot)
    finally:
        if web_runner:
            await web_runner.cleanup()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
