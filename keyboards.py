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
BTN_ADMIN_PANEL = "🛠 Админ-панель"
BTN_BACK = "← Назад"
MENU_BUTTONS = frozenset({BTN_PHOTO, BTN_TODAY, BTN_GOAL, BTN_HELP, BTN_PREMIUM, BTN_RECIPE, BTN_ADMIN,
                          BTN_ADMIN_PANEL, BTN_BACK})


PRIMARY, SUCCESS, DANGER = "primary", "success", "danger"   # синий, зелёный, красный (Bot API 9.4+)


def ib(text: str, data: str | None = None, style: str | None = None, **kw) -> InlineKeyboardButton:
    """Inline-кнопка с необязательным цветом: главное — синим, «да/купить» — зелёным, «удалить» — красным."""
    return InlineKeyboardButton(text=text, callback_data=data, style=style, **kw)


def main_menu(admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=BTN_PHOTO, style=PRIMARY)],            # главное действие — широкая синяя кнопка
        [KeyboardButton(text=BTN_RECIPE), KeyboardButton(text=BTN_TODAY)],
        [KeyboardButton(text=BTN_GOAL), KeyboardButton(text=BTN_HELP)],
        [KeyboardButton(text=BTN_PREMIUM, style=SUCCESS)],
    ]
    if admin:
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        input_field_placeholder="Пришли фото еды 📸 или опиши словами",
    )


def admin_menu(web_url: str, token: str = "") -> ReplyKeyboardMarkup:
    """Нижнее меню админа: кнопка открывает панель, «Назад» возвращает обычное меню."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_ADMIN_PANEL, style=PRIMARY, web_app=WebAppInfo(url=web_url + "/" + (f"?t={token}" if token else "")))],
            [KeyboardButton(text=BTN_BACK)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Админ",
    )


def result_kb(analysis_id: int, gift: tuple[str, int] | None = None) -> InlineKeyboardMarkup:
    """gift = (ссылка для «Поделиться», дней Premium) — кнопка «Подарить другу»."""
    rows = [
        [ib("✅ Добавить в дневник", f"add:{analysis_id}", SUCCESS)],
        [ib("⚖️ Указать вес", f"w:{analysis_id}"), ib("✏️ Исправить", f"fx:{analysis_id}")],
    ]
    if gift:
        rows.append([InlineKeyboardButton(text=f"🎁 Подарить другу {gift[1]} дн. Premium", url=gift[0])])
    rows.append([ib("🗑 Отмена", f"x:{analysis_id}", DANGER)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def today_kb(has_entries: bool) -> InlineKeyboardMarkup | None:
    if not has_entries:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib("↩️ Удалить последнюю", "del_last")],
        [ib("🧹 Очистить день", "clear_ask", DANGER)],
    ])


def confirm_clear_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        ib("↩️ Нет, оставить", "clear_no"),
        ib("🧹 Да, очистить", "clear_yes", DANGER),
    ]])


def goal_kb() -> InlineKeyboardMarkup:
    presets = [1500, 1800, 2000, 2200, 2500]
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib(f"{p}", f"goal:{p}") for p in presets],
        [ib("🧮 Рассчитать", "goal:calc", PRIMARY)],
    ])


def sex_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib("👨 Мужской", "calc:m"), ib("👩 Женский", "calc:f")],
    ])


def activity_kb() -> InlineKeyboardMarkup:
    from nutrition import ACTIVITY_LEVELS
    return InlineKeyboardMarkup(inline_keyboard=[[ib(label, f"act:{i}")] for i, (label, _) in enumerate(ACTIVITY_LEVELS)])


def calc_result_kb(t: dict[str, int]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib(f"📉 Похудение — {t['lose']} ккал", f"goal:{t['lose']}", SUCCESS)],
        [ib(f"⚖️ Поддержание — {t['keep']} ккал", f"goal:{t['keep']}", PRIMARY)],
        [ib(f"📈 Набор — {t['gain']} ккал", f"goal:{t['gain']}")],
    ])


def premium_kb(plans, invite: bool = False) -> InlineKeyboardMarkup:
    from premium import savings_percent, savings_stars

    rows = []
    for p in plans:
        label = f"{p.title} — {p.stars} ⭐"
        if p.months > 1 and savings_stars(p, plans) > 0:
            label += f" (−{savings_percent(p, plans)}%)"
        rows.append([ib(label, f"buy:{p.id}", SUCCESS)])
    if invite:
        rows.append([ib("👥 Бесплатно: пригласить друга", "invite")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def invite_kb(link: str, text: str) -> InlineKeyboardMarkup:
    from urllib.parse import quote

    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📤 Поделиться с другом", style=PRIMARY,
                              url=f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text)}")],
    ])


def prices_kb(plans) -> InlineKeyboardMarkup:
    rows = [
        [ib(f"✏️ {p.title}: {p.stars} ⭐", f"price:{p.id}")]
        for p in plans
    ]
    rows.append([ib("↩️ Вернуть цены по умолчанию", "price_reset", DANGER)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def premium_text_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib("✏️ Описание (над тарифами)", "ptext:intro")],
        [ib("✏️ Подпись (под тарифами)", "ptext:footer")],
        [ib("↩️ Вернуть тексты по умолчанию", "ptext_reset", DANGER)],
    ])


def admin_kb(web_url: str = "") -> InlineKeyboardMarkup:
    stats_btn = (
        ib("📈 Статистика (приложение)", style=PRIMARY, web_app=WebAppInfo(url=web_url + "/"))
        if web_url else ib("📈 Статистика", "adm:stats", PRIMARY)
    )
    return InlineKeyboardMarkup(inline_keyboard=[
        [stats_btn],
        [ib("💰 Цены Premium", "adm:prices"), ib("📝 Тексты меню", "adm:texts")],
        [ib("🎁 Ссылка на Premium", "adm:gift", SUCCESS)],
    ])


def admin_entry_kb(web_url: str) -> InlineKeyboardMarkup:
    """Что видно после кнопки «Админ»: открыть панель или вернуться."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib("🛠 Админ-панель", style=PRIMARY, web_app=WebAppInfo(url=web_url + "/"))],
        [ib("← Назад", "adm:back")],
    ])


def premium_prompt_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib("⭐ Premium — больше разборов", "premium", SUCCESS)]
    ])


def recipe_kb(recipe_id: int, gift: tuple[str, int] | None = None) -> InlineKeyboardMarkup:
    rows = [
        [ib("✅ Съел(а) — в дневник", f"re:{recipe_id}", SUCCESS)],
        [ib("⚖️ Вес готового", f"rc:{recipe_id}"), ib("🍽 Порции", f"rp:{recipe_id}")],
    ]
    if gift:
        rows.append([InlineKeyboardButton(text=f"🎁 Подарить другу {gift[1]} дн. Premium", url=gift[0])])
    rows.append([ib("🗑 Отмена", f"rx:{recipe_id}", DANGER)])
    return InlineKeyboardMarkup(inline_keyboard=rows)
