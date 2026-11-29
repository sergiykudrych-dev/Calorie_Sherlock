"""Кнопки: нижнее меню и inline-кнопки под сообщениями."""
from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, WebAppInfo

BTN_PHOTO = "📸 Фото еды"
BTN_TODAY = "📊 Сегодня"
BTN_GOAL = "🎯 Цель"
BTN_HELP = "❓ Помощь"
BTN_PREMIUM = "⭐ Премиум"
BTN_RECIPE = "🍳 Рецепт"
BTN_ADMIN = "🛠 Админ"
MENU_BUTTONS = frozenset({BTN_PHOTO, BTN_TODAY, BTN_GOAL, BTN_HELP, BTN_PREMIUM, BTN_RECIPE, BTN_ADMIN})


def main_menu(admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=BTN_PHOTO), KeyboardButton(text=BTN_RECIPE)],
        [KeyboardButton(text=BTN_TODAY), KeyboardButton(text=BTN_GOAL)],
        [KeyboardButton(text=BTN_PREMIUM), KeyboardButton(text=BTN_HELP)],
    ]
    if admin:
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        input_field_placeholder="Пришли фото еды 📸 или опиши словами",
    )


def result_kb(analysis_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Добавить в дневник", callback_data=f"add:{analysis_id}")],
        [
            InlineKeyboardButton(text="⚖️ Указать вес", callback_data=f"w:{analysis_id}"),
            InlineKeyboardButton(text="✏️ Исправить", callback_data=f"fx:{analysis_id}"),
        ],
        [InlineKeyboardButton(text="🗑 Отмена", callback_data=f"x:{analysis_id}")],
    ])


def today_kb(has_entries: bool) -> InlineKeyboardMarkup | None:
    if not has_entries:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="↩️ Удалить последнюю", callback_data="del_last"),
        InlineKeyboardButton(text="🧹 Очистить день", callback_data="clear_ask"),
    ]])


def confirm_clear_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Да, очистить", callback_data="clear_yes"),
        InlineKeyboardButton(text="Нет", callback_data="clear_no"),
    ]])


def goal_kb() -> InlineKeyboardMarkup:
    presets = [1500, 1800, 2000, 2200, 2500]
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=str(p), callback_data=f"goal:{p}") for p in presets],
        [InlineKeyboardButton(text="✍️ Ввести своё", callback_data="goal:custom")],
    ])


def premium_kb(plans) -> InlineKeyboardMarkup:
    from premium import savings_percent, savings_stars

    rows = []
    for p in plans:
        label = f"{p.title} — {p.stars} ⭐"
        if p.months > 1 and savings_stars(p, plans) > 0:
            label += f" (−{savings_percent(p, plans)}%)"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"buy:{p.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def prices_kb(plans) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"✏️ {p.title}: {p.stars} ⭐", callback_data=f"price:{p.id}")]
        for p in plans
    ]
    rows.append([InlineKeyboardButton(text="↩️ Вернуть цены по умолчанию", callback_data="price_reset")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def premium_text_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Описание (над тарифами)", callback_data="ptext:intro")],
        [InlineKeyboardButton(text="✏️ Подпись (под тарифами)", callback_data="ptext:footer")],
        [InlineKeyboardButton(text="↩️ Вернуть тексты по умолчанию", callback_data="ptext_reset")],
    ])


def admin_kb(web_url: str = "") -> InlineKeyboardMarkup:
    stats_btn = (
        InlineKeyboardButton(text="📈 Статистика (приложение)", web_app=WebAppInfo(url=web_url + "/"))
        if web_url else InlineKeyboardButton(text="📈 Статистика", callback_data="adm:stats")
    )
    return InlineKeyboardMarkup(inline_keyboard=[
        [stats_btn],
        [InlineKeyboardButton(text="💰 Цены Premium", callback_data="adm:prices"),
         InlineKeyboardButton(text="📝 Тексты меню", callback_data="adm:texts")],
        [InlineKeyboardButton(text="🎁 Ссылка на Premium", callback_data="adm:gift")],
        [InlineKeyboardButton(text="📊 Статистика моделей", callback_data="adm:bench")],
    ])


def premium_prompt_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⭐ Premium — больше разборов", callback_data="premium")]
    ])


def recipe_kb(recipe_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⚖️ Вес готового", callback_data=f"rc:{recipe_id}"),
            InlineKeyboardButton(text="🍽 Порции", callback_data=f"rp:{recipe_id}"),
        ],
        [InlineKeyboardButton(text="✅ Съел(а) — в дневник", callback_data=f"re:{recipe_id}")],
        [InlineKeyboardButton(text="🗑 Отмена", callback_data=f"rx:{recipe_id}")],
    ])
