"""Режим «Рецепт»: продукты с граммами (текст или фото) -> итого, на 100 г готового, ужарка, порции."""
from __future__ import annotations

import logging
import re

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.chat_action import ChatActionSender

from ai import AIClient
from common import can_escalate, check_limit, download_compressed, explain_error, require_premium, reward_referrer
from config import Config, today_str
from db import Database
from formatting import format_recipe
from keyboards import BTN_RECIPE, MENU_BUTTONS, recipe_kb
from referrals import gift_button
from recipe import eaten, set_cooked_weight, set_servings

log = logging.getLogger("sherlock.recipe")
router = Router()


class RecipeFlow(StatesGroup):
    wait_input = State()
    cooked = State()
    portions = State()
    eaten = State()


# обычный текст пользователя: не команда и не кнопка нижнего меню
PLAIN_TEXT = (F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTONS))

PROMPT = (
    "🍳 Пришли рецепт: продукты с граммами (текстом) или фото рецепта.\n\n"
    "Пример:\n<i>курица 500 г, рис 300 г, морковь 150 г, масло 40 г, вода 600 мл</i>\n\n"
    "Если уже знаешь, сколько вышло готового, допиши: «вышло 1500 г»."
)


async def _kb(message: Message, db: Database, recipe_id: int):
    return recipe_kb(recipe_id, await gift_button(message.bot, db, message.chat.id))


async def run_recipe(
    message: Message, *, cfg: Config, db: Database, ai: AIClient,
    user_id: int, file_id: str | None, image: bytes | None, text: str | None,
) -> None:
    status = await message.answer("🍳 Считаю рецепт…")
    allow = await can_escalate(cfg, db, user_id)
    try:
        async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):
            recipe = await ai.analyze_recipe(image=image, text=text, allow_escalation=allow)
    except Exception as e:
        log.exception("Ошибка расчёта рецепта")
        await status.edit_text("😵 Не получилось посчитать рецепт. Попробуй ещё раз.\n" + explain_error(e))
        return

    await db.add_usage(user_id, today_str(cfg.timezone))
    await reward_referrer(message.bot, db, cfg, user_id)
    if not recipe["is_recipe"]:
        await status.edit_text(
            "🤔 Не нашёл продукты. Напиши их списком с граммами, например:\n"
            "<i>курица 500 г, рис 300 г, масло 40 г</i> — или пришли фото рецепта."
        )
        return
    recipe_id = await db.save_analysis(user_id, file_id, recipe)
    await status.edit_text(format_recipe(recipe), reply_markup=await _kb(message, db, recipe_id))


# ---------------------------------------------------------------- вход в режим

@router.message(Command("recipe"))
@router.message(F.text == BTN_RECIPE)
async def cmd_recipe(
    message: Message, state: FSMContext, db: Database, cfg: Config, ai: AIClient,
    command: CommandObject | None = None,
) -> None:
    await state.clear()
    uid = message.from_user.id
    await db.ensure_user(uid)
    if not await require_premium(message, cfg, db, uid):
        return
    args = (command.args or "").strip() if command else ""
    if args:  # «/recipe курица 500 г, рис 300 г…» — считаем сразу
        if await check_limit(message, cfg, db, uid):
            await run_recipe(message, cfg=cfg, db=db, ai=ai, user_id=uid,
                             file_id=None, image=None, text=args[:3000])
        return
    await state.set_state(RecipeFlow.wait_input)
    await message.answer(PROMPT)


@router.message(F.photo, F.caption.startswith("/recipe"))
async def photo_with_command(
    message: Message, state: FSMContext, bot: Bot, db: Database, cfg: Config, ai: AIClient
) -> None:
    await _recipe_from_photo(message, state, bot, db, cfg, ai, message.caption[len("/recipe"):].strip())


@router.message(RecipeFlow.wait_input, F.photo)
async def photo_in_mode(
    message: Message, state: FSMContext, bot: Bot, db: Database, cfg: Config, ai: AIClient
) -> None:
    await _recipe_from_photo(message, state, bot, db, cfg, ai, (message.caption or "").strip())


async def _recipe_from_photo(message, state, bot, db, cfg, ai, extra: str) -> None:
    await state.clear()
    uid = message.from_user.id
    await db.ensure_user(uid)
    if not await require_premium(message, cfg, db, uid) or not await check_limit(message, cfg, db, uid):
        return
    photo = message.photo[-1]
    try:
        image = await download_compressed(bot, photo.file_id, cfg.image_max_side)
    except Exception:
        log.exception("Не удалось скачать фото рецепта")
        await message.answer("😕 Не смог открыть фото. Пришли его ещё раз.")
        return
    await run_recipe(message, cfg=cfg, db=db, ai=ai, user_id=uid,
                     file_id=photo.file_id, image=image, text=extra[:500] or None)


@router.message(RecipeFlow.wait_input, *PLAIN_TEXT)
async def text_in_mode(message: Message, state: FSMContext, db: Database, cfg: Config, ai: AIClient) -> None:
    await state.clear()
    uid = message.from_user.id
    if not await check_limit(message, cfg, db, uid):
        return
    await run_recipe(message, cfg=cfg, db=db, ai=ai, user_id=uid,
                     file_id=None, image=None, text=message.text.strip()[:3000])


# ---------------------------------------------------------------- кнопки под рецептом

async def _load(cb: CallbackQuery, db: Database):
    recipe_id = int(cb.data.split(":", 1)[1])
    row = await db.get_analysis(cb.from_user.id, recipe_id)
    if not row or row["data"].get("kind") != "recipe":
        await cb.answer("Рецепт устарел — пришли его ещё раз", show_alert=True)
        return None, None
    return recipe_id, row["data"]


@router.callback_query(F.data.startswith("rc:"))
async def cb_cooked(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    recipe_id, _ = await _load(cb, db)
    if recipe_id is None:
        return
    await state.set_state(RecipeFlow.cooked)
    await state.update_data(recipe_id=recipe_id)
    await cb.message.answer("⚖️ Сколько граммов получилось готового блюда? Взвесь всё и напиши число, например 1450.")
    await cb.answer()


@router.callback_query(F.data.startswith("rp:"))
async def cb_portions(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    recipe_id, _ = await _load(cb, db)
    if recipe_id is None:
        return
    await state.set_state(RecipeFlow.portions)
    await state.update_data(recipe_id=recipe_id)
    await cb.message.answer("🍽 На сколько одинаковых порций делишь блюдо? Напиши число, например 4.")
    await cb.answer()


@router.callback_query(F.data.startswith("re:"))
async def cb_eaten(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    recipe_id, _ = await _load(cb, db)
    if recipe_id is None:
        return
    await state.set_state(RecipeFlow.eaten)
    await state.update_data(recipe_id=recipe_id)
    await cb.message.answer("✅ Сколько граммов готового блюда ты съел(а)? Напиши число, например 250.")
    await cb.answer()


@router.callback_query(F.data.startswith("rx:"))
async def cb_cancel(cb: CallbackQuery, db: Database) -> None:
    await db.delete_analysis(cb.from_user.id, int(cb.data.split(":", 1)[1]))
    await cb.message.delete()
    await cb.answer("Удалено")


# ---------------------------------------------------------------- ввод чисел

def _number(text: str) -> float | None:
    m = re.search(r"\d+(?:[.,]\d+)?", text)
    return float(m.group().replace(",", ".")) if m else None


@router.message(RecipeFlow.cooked, *PLAIN_TEXT)
async def on_cooked(message: Message, state: FSMContext, db: Database) -> None:
    grams = _number(message.text)
    if grams is None or not 10 <= grams <= 100000:
        await message.answer("Нужно число граммов от 10 до 100000, например 1450. /cancel — отмена.")
        return
    recipe_id = (await state.get_data())["recipe_id"]
    row = await db.get_analysis(message.from_user.id, recipe_id)
    await state.clear()
    if not row:
        await message.answer("Рецепт устарел — пришли его ещё раз.")
        return
    updated = set_cooked_weight(row["data"], grams)
    await db.update_analysis(recipe_id, updated)
    await message.answer(format_recipe(updated), reply_markup=await _kb(message, db, recipe_id))


@router.message(RecipeFlow.portions, *PLAIN_TEXT)
async def on_portions(message: Message, state: FSMContext, db: Database) -> None:
    n = _number(message.text)
    if n is None or not 1 <= n <= 50:
        await message.answer("Нужно целое число порций от 1 до 50. /cancel — отмена.")
        return
    recipe_id = (await state.get_data())["recipe_id"]
    row = await db.get_analysis(message.from_user.id, recipe_id)
    await state.clear()
    if not row:
        await message.answer("Рецепт устарел — пришли его ещё раз.")
        return
    updated = set_servings(row["data"], round(n))
    await db.update_analysis(recipe_id, updated)
    await message.answer(format_recipe(updated), reply_markup=await _kb(message, db, recipe_id))


@router.message(RecipeFlow.eaten, *PLAIN_TEXT)
async def on_eaten(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    grams = _number(message.text)
    if grams is None or not 1 <= grams <= 5000:
        await message.answer("Нужно число граммов от 1 до 5000, например 250. /cancel — отмена.")
        return
    uid = message.from_user.id
    recipe_id = (await state.get_data())["recipe_id"]
    row = await db.get_analysis(uid, recipe_id)
    await state.clear()
    if not row:
        await message.answer("Рецепт устарел — пришли его ещё раз.")
        return
    recipe = row["data"]
    part = eaten(recipe, grams)
    day = today_str(cfg.timezone)
    await db.add_entry(uid, day, f"{recipe['dish']} ({grams:.0f} г)", grams,
                       part["kcal"], part["protein"], part["fat"], part["carbs"])
    entries = await db.day_entries(uid, day)
    total = sum(e["kcal"] for e in entries)
    goal = await db.get_goal(uid)
    await message.answer(
        f"✅ Добавлено в дневник: {grams:.0f} г — <b>{part['kcal']:.0f} ккал</b> "
        f"(Б {part['protein']:.0f} · Ж {part['fat']:.0f} · У {part['carbs']:.0f}).\n"
        f"Сегодня: <b>{total:.0f} / {goal} ккал</b>"
    )
