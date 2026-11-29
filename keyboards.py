"""Кнопки: нижнее меню и inline-кнопки под сообщениями."""
from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

BTN_PHOTO = "📸 Фото еды"
BTN_TODAY = "📊 Сегодня"
BTN_GOAL = "🎯 Цель"
BTN_HELP = "❓ Помощь"
BTN_PREMIUM = "⭐ Премиум"


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_PHOTO)],
            [KeyboardButton(text=BTN_TODAY), KeyboardButton(text=BTN_GOAL)],
            [KeyboardButton(text=BTN_PREMIUM), KeyboardButton(text=BTN_HELP)],
        ],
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


def premium_kb() -> InlineKeyboardMarkup:
    from premium import PLANS, savings_percent

    rows = []
    for p in PLANS:
        label = f"{p.title} — {p.stars} ⭐"
        if p.months > 1:
            label += f" (−{savings_percent(p)}%)"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"buy:{p.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def premium_prompt_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⭐ Premium — больше разборов", callback_data="premium")]
    ])
