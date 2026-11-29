"""Premium за Telegram Stars: меню тарифов, оплата, поддержка и админ-команды (цены, выдача, возврат)."""
from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup,
                           LabeledPrice, Message, PreCheckoutQuery)

from adminauth import make_admin_token
from common import ref_days
from config import Config
from db import Database
from formatting import esc, format_bench_stats, format_stats
from keyboards import BTN_ADMIN, BTN_BACK, BTN_PREMIUM, admin_entry_kb, admin_kb, admin_menu, main_menu, MENU_BUTTONS, premium_kb, premium_text_kb, prices_kb
from premium import (
    DEFAULT_PLANS, MAX_STARS, MIN_STARS, default_plan, get_plan, make_payload, parse_payload,
    savings_percent, savings_stars, with_prices,
)

log = logging.getLogger("sherlock.pay")
router = Router()

ADMIN_ONLY = "Нет такой команды."


class PriceFlow(StatesGroup):
    value = State()


class TextFlow(StatesGroup):
    value = State()


class GiftFlow(StatesGroup):
    value = State()


async def load_plans(db: Database):
    """Актуальные тарифы: цены по умолчанию + изменения, сделанные админом."""
    return with_prices(await db.get_prices())


def fmt_date(dt: datetime, tz: str) -> str:
    return dt.astimezone(ZoneInfo(tz)).strftime("%d.%m.%Y")


DEFAULT_FOOTER = "Оплата звёздами Telegram. Автопродления нет: при повторной покупке срок просто добавляется."
TEXT_LABELS = {"intro": "описание над тарифами", "footer": "подпись под тарифами"}
MAX_TEXT = 1500


def default_intro(cfg: Config) -> str:
    lines = [
        f"Вместо {cfg.daily_limit} разборов в день — <b>{cfg.premium_daily_limit}</b>.",
        "🍳 Расчёт рецептов (калории блюда, на 100 г, ужарка) — только в Premium.",
    ]
    if cfg.escalation_mode == "premium" and cfg.escalation_model:
        lines.append("Для сложных блюд бот подключает более сильную модель — результат точнее.")
    return "\n".join(lines)


def premium_text(cfg: Config, until: datetime | None, plans, intro: str | None = None,
                 footer: str | None = None) -> str:
    lines = ["⭐ <b>Calorie Sherlock Premium</b>", ""]
    if until:
        lines += [f"✅ Premium активен до <b>{fmt_date(until, cfg.timezone)}</b>", ""]
    lines += [intro or default_intro(cfg), ""]
    for p in plans:
        line = f"• <b>{p.title}</b> — {p.stars} ⭐"
        if p.months > 1 and savings_stars(p, plans) > 0:
            line += f"\n   выгода {savings_stars(p, plans)} ⭐ (−{savings_percent(p, plans)}%)"
        lines.append(line)
    lines += ["", footer or DEFAULT_FOOTER]
    return "\n".join(lines)


async def send_premium_menu(message: Message, db: Database, cfg: Config, user_id: int) -> None:
    plans = await load_plans(db)
    until = await db.get_premium_until(user_id)
    text = premium_text(cfg, until, plans, await db.get_setting("text:intro"), await db.get_setting("text:footer"))
    friend, inviter = await ref_days(db)
    await message.answer(text, reply_markup=premium_kb(plans, invite=friend > 0 or inviter > 0))


@router.message(Command("premium"))
@router.message(F.text == BTN_PREMIUM)
async def cmd_premium(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    await send_premium_menu(message, db, cfg, message.from_user.id)


@router.callback_query(F.data == "premium")
async def cb_premium(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    await send_premium_menu(cb.message, db, cfg, cb.from_user.id)
    await cb.answer()


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    plan = get_plan(await load_plans(db), cb.data.split(":", 1)[1])
    if not plan:
        await cb.answer("Тариф не найден", show_alert=True)
        return
    await cb.message.answer_invoice(
        title=f"Premium — {plan.title}",
        description=f"{cfg.premium_daily_limit} разборов еды в день на срок: {plan.title}.",
        payload=make_payload(plan, cb.from_user.id),
        currency="XTR",  # Telegram Stars; provider_token для звёзд не нужен
        prices=[LabeledPrice(label=plan.title, amount=plan.stars)],
    )
    await cb.answer()


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery, db: Database) -> None:
    """Telegram ждёт ответ не дольше 10 секунд. Цену берём из payload счёта: если админ изменил
    тариф после выставления счёта, человек всё равно платит ту сумму, которую видел."""
    parsed = parse_payload(query.invoice_payload)
    ok = False
    if parsed and query.currency == "XTR" and parsed[1] == str(query.from_user.id):
        plan, _, stars = parsed
        if stars is None:  # счёт старого формата — сверяем с текущей ценой
            current = get_plan(await load_plans(db), plan.id)
            stars = current.stars if current else None
        ok = stars is not None and query.total_amount == stars
    if ok:
        await query.answer(ok=True)
    else:
        log.warning("Отклонён pre_checkout: payload=%r amount=%s", query.invoice_payload, query.total_amount)
        await query.answer(ok=False, error_message="Не удалось проверить заказ. Открой /premium и попробуй снова.")


@router.message(F.successful_payment)
async def on_paid(message: Message, db: Database, cfg: Config) -> None:
    pay = message.successful_payment
    uid = message.from_user.id
    parsed = parse_payload(pay.invoice_payload)
    if not parsed or pay.currency != "XTR":
        log.error("Нераспознанный платёж: user=%s payload=%r charge=%s", uid, pay.invoice_payload,
                  pay.telegram_payment_charge_id)
        await message.answer("Платёж получен, но тариф не распознан. Напиши в поддержку: /paysupport")
        return
    plan = parsed[0]  # срок берём из тарифа по умолчанию — меняется только цена
    until = await db.add_payment(uid, plan.id, plan.days, pay.total_amount, pay.telegram_payment_charge_id)
    if until is None:
        return  # этот платёж уже учтён
    log.info("Оплата: user=%s plan=%s stars=%s", uid, plan.id, pay.total_amount)
    await message.answer(
        f"🎉 Спасибо! Premium активен до <b>{fmt_date(until, cfg.timezone)}</b>.\n"
        f"Теперь {cfg.premium_daily_limit} разборов в день.\n\n"
        f"Номер платежа (для поддержки): <code>{esc(pay.telegram_payment_charge_id)}</code>"
    )


@router.message(Command("paysupport"))
async def cmd_paysupport(message: Message, cfg: Config) -> None:
    who = esc(cfg.support_contact) if cfg.support_contact else "владельцу бота"
    await message.answer(
        f"💬 По вопросам оплаты и возврата напиши {who} и укажи номер платежа "
        "(он приходит в сообщении после покупки)."
    )


# ---------------------------------------------------------------- админам: цены

def prices_text(plans) -> str:
    lines = ["💰 <b>Цены Premium</b> (в звёздах ⭐)", ""]
    for p in plans:
        default = default_plan(p.id)
        mark = "" if default and default.stars == p.stars else f" <i>(по умолчанию {default.stars})</i>"
        line = f"• {p.title} — <b>{p.stars}</b>{mark}"
        if p.months > 1:
            s = savings_stars(p, plans)
            line += f"\n   выгода: {s} ⭐ ({savings_percent(p, plans)}%)" if s > 0 else "\n   ⚠️ выгоды нет: дороже или равно помесячной оплате"
        lines.append(line)
    lines += ["", "Нажми на тариф, чтобы изменить цену. Новая цена сразу появится в меню /premium.",
              f"Допустимо от {MIN_STARS} до {MAX_STARS} ⭐. Уже выставленные счета оплачиваются по старой цене."]
    return "\n".join(lines)


async def send_prices(message: Message, db: Database) -> None:
    plans = await load_plans(db)
    await message.answer(prices_text(plans), reply_markup=prices_kb(plans))


@router.message(Command("prices"))
async def cmd_prices(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    await send_prices(message, db)


@router.callback_query(F.data.startswith("price:"))
async def cb_price(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    if cb.from_user.id not in cfg.admin_ids:
        await cb.answer("Нет такой команды", show_alert=True)
        return
    plan = get_plan(await load_plans(db), cb.data.split(":", 1)[1])
    if not plan:
        await cb.answer("Тариф не найден", show_alert=True)
        return
    await state.set_state(PriceFlow.value)
    await state.update_data(plan_id=plan.id)
    await cb.message.answer(
        f"Новая цена для «{plan.title}» в звёздах. Сейчас {plan.stars} ⭐.\n"
        f"Напиши число от {MIN_STARS} до {MAX_STARS} (/cancel — отмена)."
    )
    await cb.answer()


@router.callback_query(F.data == "price_reset")
async def cb_price_reset(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if cb.from_user.id not in cfg.admin_ids:
        await cb.answer("Нет такой команды", show_alert=True)
        return
    await db.reset_prices()
    await cb.answer("Цены сброшены")
    await send_prices(cb.message, db)


@router.message(PriceFlow.value, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTONS))
async def on_price_value(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    if message.from_user.id not in cfg.admin_ids:
        await state.clear()
        await message.answer(ADMIN_ONLY)
        return
    m = re.search(r"\d+", message.text)
    stars = int(m.group()) if m else 0
    if not MIN_STARS <= stars <= MAX_STARS:
        await message.answer(f"Нужно число от {MIN_STARS} до {MAX_STARS}. /cancel — отмена.")
        return
    plan_id = (await state.get_data())["plan_id"]
    await state.clear()
    await db.set_price(plan_id, stars)
    await message.answer("✅ Цена обновлена.")
    await send_prices(message, db)


@router.message(Command("setprice"))
async def cmd_setprice(message: Message, command: CommandObject, db: Database, cfg: Config) -> None:
    """/setprice <тариф> <звёзд>, тариф: m1 (1 месяц), m3 (3 месяца), y1 (год)."""
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    args = (command.args or "").split()
    ids = ", ".join(p.id for p in DEFAULT_PLANS)
    if len(args) != 2 or not default_plan(args[0]) or not args[1].isdigit() \
            or not MIN_STARS <= int(args[1]) <= MAX_STARS:
        await message.answer(f"Формат: /setprice <тариф> <звёзд {MIN_STARS}–{MAX_STARS}>\nТарифы: {ids}")
        return
    await db.set_price(args[0], int(args[1]))
    await send_prices(message, db)


# ---------------------------------------------------------------- админ-панель

ADMIN_PANEL = (
    "🛠 <b>Админ-панель</b>\n\n"
    "<b>Premium</b>\n"
    "/prices — цены тарифов (кнопки)\n"
    "/setprice &lt;m1|m3|y1&gt; &lt;звёзд&gt; — цена одной командой\n"
    "/premiumtext — тексты меню Premium\n"
    "/grant &lt;id или @ник&gt; &lt;дней&gt; — выдать Premium бесплатно\n"
    "/revoke &lt;id или @ник&gt; [дней] — забрать Premium (весь или часть дней)\n"
    "/users [ник или ID] — найти человека и его ID\n"
    "/gift &lt;дней&gt; [мест] — ссылка-подарок на Premium (по умолчанию 1 место)\n"
    "/gifts — список ссылок и сколько раз использованы\n"
    "/delgift &lt;код&gt; — отключить ссылку\n"
    "/refund &lt;номер платежа&gt; — вернуть звёзды\n\n"
    "/refset &lt;другу&gt; &lt;пригласившему&gt; [друзей] — бонус-дни за приглашение (0 0 — выключить)\n\n"
    "<b>Статистика</b>\n"
    "/stats — пользователи, разборы, доход (текстом)"
)


@router.message(Command("admin"))
@router.message(F.text == BTN_ADMIN)
async def cmd_admin(message: Message, state: FSMContext, cfg: Config) -> None:
    await state.clear()
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    if cfg.web_url:
        text = ("🛠 <b>Админ</b>\n\nВсё в одном приложении: статистика, люди и Premium, цены и тексты, "
                "ссылки и реклама, платежи.")
        if (message.text or "").startswith("/"):   # команда: запасной вариант с кнопкой в сообщении
            await message.answer(text, reply_markup=admin_entry_kb(cfg.web_url))
        else:                                      # кнопка меню: панель и «Назад» внизу, вместо обычного меню
            await message.answer(text, reply_markup=admin_menu(cfg.web_url, make_admin_token(message.from_user.id, cfg.bot_token)))
        return
    note = (
        "\n\n⚠️ Мини-приложение выключено: бот не видит адрес сайта. Создай домен в Railway "
        "(Settings → Networking → Generate Domain) и, если после перезапуска так же, добавь переменную "
        "<code>WEB_URL</code> со своим адресом https://…"
    )
    await message.answer(ADMIN_PANEL + note, reply_markup=admin_kb(cfg.web_url))


@router.message(F.text == BTN_BACK)
async def btn_back(message: Message, state: FSMContext, cfg: Config) -> None:
    await state.clear()
    if message.from_user.id in cfg.admin_ids:
        await message.answer("Главное меню 👇", reply_markup=main_menu(True))


@router.callback_query(F.data == "adm:back")
async def cb_admin_back(cb: CallbackQuery) -> None:
    try:
        await cb.message.delete()
    except Exception:  # noqa: BLE001 — сообщение уже удалено или старое
        await cb.message.edit_text("Ок 👌")
    await cb.answer()


@router.message(Command("stats"))
async def cmd_stats(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    await message.answer(format_stats(await db.stats(cfg.timezone)))


@router.callback_query(F.data.startswith("adm:"))
async def cb_admin(cb: CallbackQuery, state: FSMContext, db: Database, cfg: Config) -> None:
    if cb.from_user.id not in cfg.admin_ids:
        await cb.answer("Нет такой команды", show_alert=True)
        return
    await state.clear()
    what = cb.data.split(":", 1)[1]
    if what == "stats":
        await cb.message.answer(format_stats(await db.stats(cfg.timezone)))
    elif what == "prices":
        await send_prices(cb.message, db)
    elif what == "gift":
        await state.set_state(GiftFlow.value)
        await cb.message.answer("На сколько дней и сколько человек? Напиши: <code>30</code> (одному) или "
                                "<code>7 50</code> (7 дней, 50 человек). /cancel — отмена.")
    elif what == "texts":
        await cb.message.answer(
            "Так сейчас выглядит меню /premium:\n\n"
            + premium_text(cfg, None, await load_plans(db), await db.get_setting("text:intro"),
                           await db.get_setting("text:footer")),
            reply_markup=premium_text_kb(),
        )
    elif what == "bench":
        await cb.message.answer(format_bench_stats(await db.bench_stats(cb.from_user.id)))
    await cb.answer()


# ---------------------------------------------------------------- админам: тексты меню

@router.message(Command("premiumtext"))
async def cmd_premiumtext(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    await state.clear()
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    plans = await load_plans(db)
    await message.answer(
        "Так сейчас выглядит меню /premium:\n\n"
        + premium_text(cfg, None, plans, await db.get_setting("text:intro"), await db.get_setting("text:footer")),
        reply_markup=premium_text_kb(),
    )


@router.callback_query(F.data.startswith("ptext:"))
async def cb_ptext(cb: CallbackQuery, state: FSMContext, cfg: Config) -> None:
    part = cb.data.split(":", 1)[1]
    if cb.from_user.id not in cfg.admin_ids or part not in TEXT_LABELS:
        await cb.answer("Нет такой команды", show_alert=True)
        return
    await state.set_state(TextFlow.value)
    await state.update_data(part=part)
    await cb.message.answer(
        f"Пришли новый текст: {TEXT_LABELS[part]}. Можно форматировать (жирный, курсив) прямо в Telegram, "
        f"до {MAX_TEXT} символов. /cancel — отмена."
    )
    await cb.answer()


@router.callback_query(F.data == "ptext_reset")
async def cb_ptext_reset(cb: CallbackQuery, db: Database, cfg: Config) -> None:
    if cb.from_user.id not in cfg.admin_ids:
        await cb.answer("Нет такой команды", show_alert=True)
        return
    await db.delete_setting("text:intro")
    await db.delete_setting("text:footer")
    await cb.answer("Тексты сброшены")
    await cb.message.answer("↩️ Тексты возвращены по умолчанию. Смотри /premium.")


@router.message(TextFlow.value, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTONS))
async def on_ptext_value(message: Message, state: FSMContext, db: Database, cfg: Config) -> None:
    if message.from_user.id not in cfg.admin_ids:
        await state.clear()
        await message.answer(ADMIN_ONLY)
        return
    if len(message.html_text) > MAX_TEXT:
        await message.answer(f"Слишком длинно: максимум {MAX_TEXT} символов. Сократи и пришли снова.")
        return
    part = (await state.get_data())["part"]
    await state.clear()
    await db.set_setting(f"text:{part}", message.html_text)
    await message.answer("✅ Текст обновлён. Проверь: /premium")


# ---------------------------------------------------------------- админам: выдача и возврат

def parse_days(raw: str) -> int | None:
    return int(raw) if raw.isdigit() and 1 <= int(raw) <= 3650 else None


@router.message(Command("grant"))
async def cmd_grant(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config) -> None:
    """/grant <user_id или @ник> <дней> — выдать Premium без оплаты."""
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    args = (command.args or "").split()
    days = parse_days(args[1]) if len(args) == 2 else None
    if days is None:
        await message.answer("Формат: /grant &lt;id или @ник&gt; &lt;дней 1–3650&gt;\n"
                             "Ник работает, если человек уже писал боту.")
        return
    who = args[0]
    if who.lstrip("-").isdigit():
        uid = int(who)
    else:
        uid = await db.find_user_by_username(who)
        if uid is None:
            await message.answer(f"Не нашёл {esc(who)}: человек ещё не писал боту. Пришли его числовой ID "
                                 "или создай ссылку-подарок: /gift")
            return
    until = await db.grant_premium(uid, days)
    await message.answer(f"✅ Premium для {esc(who)} до {fmt_date(until, cfg.timezone)}")
    try:  # человек узнает о подарке сразу
        await bot.send_message(uid, f"🎁 Тебе подарили Premium на {days} дн.! Активен до "
                                    f"<b>{fmt_date(until, cfg.timezone)}</b>. Рецепты и {cfg.premium_daily_limit} разборов в день уже доступны.")
    except Exception:  # noqa: BLE001 — человек мог не запускать бота или заблокировать его
        await message.answer("ℹ️ Сообщить ему не получилось (он не запускал бота), но Premium выдан.")


async def resolve_user(db: Database, who: str) -> int | None:
    if who.lstrip("-").isdigit():
        return int(who)
    return await db.find_user_by_username(who)


@router.message(Command("users"))
async def cmd_users(message: Message, command: CommandObject, db: Database, cfg: Config) -> None:
    """/users [ник или ID] — последние пользователи с ID, чтобы выдать/забрать Premium."""
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    rows = await db.list_users((command.args or "").strip() or None)
    if not rows:
        await message.answer("Никого не нашёл.")
        return
    now = datetime.now(timezone.utc)
    lines = []
    for r in rows:
        nick = f"@{r['username']}" if r["username"] else "без ника"
        prem = r["premium_until"]
        tail = f"⭐ до {prem:%d.%m.%Y}" if prem and prem > now else "—"
        lines.append(f"<code>{r['user_id']}</code> · {nick} · {tail}")
    head = "👥 Найдено:" if command.args else "👥 Последние пользователи:"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text=f"📋 {r['user_id']}" + (f" · @{r['username']}" if r["username"] else ""),
        copy_text=CopyTextButton(text=str(r["user_id"])))] for r in rows])
    await message.answer(head + "\n\n" + "\n".join(lines) + "\n\nНажми на кнопку с ID — он скопируется.",
                         reply_markup=kb)


@router.message(Command("revoke"))
async def cmd_revoke(message: Message, command: CommandObject, db: Database, cfg: Config) -> None:
    """/revoke <id или @ник> [дней] — забрать Premium целиком или убавить дни."""
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    args = (command.args or "").split()
    days = parse_days(args[1]) if len(args) == 2 else None
    if len(args) not in (1, 2) or (len(args) == 2 and days is None):
        await message.answer("Формат: /revoke &lt;id или @ник&gt; — забрать весь Premium\n"
                             "или /revoke &lt;id или @ник&gt; &lt;дней&gt; — убрать часть дней.")
        return
    uid = await resolve_user(db, args[0])
    if uid is None:
        await message.answer(f"Не нашёл {esc(args[0])}: человек ещё не писал боту. Используй числовой ID.")
        return
    before = await db.get_premium_until(uid)
    if before is None:
        await message.answer(f"У {esc(args[0])} и так нет Premium.")
        return
    until = await db.revoke_premium(uid, days)
    if until is None:
        await message.answer(f"🚫 Premium у {esc(args[0])} снят полностью.")
    else:
        await message.answer(f"✂️ У {esc(args[0])} убрано {days} дн. Теперь Premium до {fmt_date(until, cfg.timezone)}.")


# ---------------------------------------------------------------- подарки: ссылки на Premium

def parse_gift_args(raw: str) -> tuple[int, int] | None:
    """«30» или «30 5» -> (дней, мест)."""
    parts = raw.split()
    if not 1 <= len(parts) <= 2:
        return None
    days = parse_days(parts[0])
    uses = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else (1 if len(parts) == 1 else 0)
    return (days, uses) if days and 1 <= uses <= 1000 else None


async def make_gift_link(bot: Bot, db: Database, admin_id: int, days: int, uses: int) -> str:
    code = secrets.token_urlsafe(6).replace("-", "x").replace("_", "y")
    await db.create_gift(code, days, uses, admin_id)
    return f"https://t.me/{(await bot.me()).username}?start=gift_{code}"


GIFT_USAGE = "Формат: /gift &lt;дней 1–3650&gt; [мест 1–1000]\nПримеры: /gift 30 — одному человеку; /gift 7 50 — на 50 человек."


async def send_gift(message: Message, bot: Bot, db: Database, admin_id: int, raw: str) -> bool:
    parsed = parse_gift_args(raw)
    if not parsed:
        await message.answer(GIFT_USAGE)
        return False
    days, uses = parsed
    link = await make_gift_link(bot, db, admin_id, days, uses)
    await message.answer(
        f"🎁 Ссылка на Premium: <b>{days} дн.</b>, мест: <b>{uses}</b>\n\n{link}\n\n"
        "Перешлёшь человеку — он нажмёт «Start», и Premium включится сам. Один человек может использовать ссылку один раз."
    )
    return True


@router.message(Command("gift"))
async def cmd_gift(message: Message, command: CommandObject, state: FSMContext, bot: Bot, db: Database,
                   cfg: Config) -> None:
    await state.clear()
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    if command.args:
        await send_gift(message, bot, db, message.from_user.id, command.args)
    else:
        await state.set_state(GiftFlow.value)
        await message.answer("На сколько дней и сколько человек? Напиши: <code>30</code> (одному) или "
                             "<code>7 50</code> (7 дней, 50 человек). /cancel — отмена.")


@router.message(GiftFlow.value, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTONS))
async def on_gift_value(message: Message, state: FSMContext, bot: Bot, db: Database, cfg: Config) -> None:
    if message.from_user.id not in cfg.admin_ids:
        await state.clear()
        await message.answer(ADMIN_ONLY)
        return
    if await send_gift(message, bot, db, message.from_user.id, message.text):
        await state.clear()


@router.message(Command("gifts"))
async def cmd_gifts(message: Message, bot: Bot, db: Database, cfg: Config) -> None:
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    rows = await db.list_gifts()
    if not rows:
        await message.answer("Ссылок-подарков пока нет. Создать: /gift 30")
        return
    me = (await bot.me()).username
    lines = ["🎁 <b>Ссылки-подарки</b> (последние 20)", ""]
    for r in rows:
        lines.append(f"<code>{r['code']}</code> — {r['days']} дн., использовано {r['used']}/{r['max_uses']}\n"
                     f"https://t.me/{me}?start=gift_{r['code']}")
    lines += ["", "Отключить: /delgift &lt;код&gt;"]
    await message.answer("\n".join(lines), disable_web_page_preview=True)


@router.message(Command("delgift"))
async def cmd_delgift(message: Message, command: CommandObject, db: Database, cfg: Config) -> None:
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    code = (command.args or "").strip()
    ok = bool(code) and await db.delete_gift(code)
    await message.answer("🗑 Ссылка отключена. Уже выданный Premium остаётся." if ok else "Формат: /delgift &lt;код&gt;. Такого кода нет.")


@router.message(Command("start", magic=F.args.startswith("gift_")))
async def cmd_start_gift(message: Message, command: CommandObject, state: FSMContext, db: Database, cfg: Config) -> None:
    """Человек перешёл по ссылке-подарку."""
    await state.clear()
    uid = message.from_user.id
    await db.ensure_user(uid)
    status, until, days = await db.redeem_gift(command.args[len("gift_"):], uid)
    if status == "ok":
        await message.answer(
            f"🎁 Premium на <b>{days} дн.</b> активирован! Действует до <b>{fmt_date(until, cfg.timezone)}</b>.\n"
            f"Теперь {cfg.premium_daily_limit} разборов в день и расчёт рецептов 🍳.\n\n"
            "Пришли фото еды — и начнём 📸",
            reply_markup=main_menu(uid in cfg.admin_ids),
        )
        return
    text = {"already": "Ты уже использовал(а) эту ссылку 🙂", "used_up": "Эта ссылка уже закончилась.",
            "not_found": "Такой ссылки нет или она отключена."}[status]
    await message.answer(text + "\nПришли фото еды — и я посчитаю калории 📸", reply_markup=main_menu(uid in cfg.admin_ids))


@router.message(Command("refund"))
async def cmd_refund(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config) -> None:
    """/refund <номер платежа> — вернуть звёзды и снять купленные дни."""
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    charge_id = (command.args or "").strip()
    row = await db.get_payment(charge_id) if charge_id else None
    if not row:
        await message.answer("Формат: /refund <номер платежа>. Платёж с таким номером не найден.")
        return
    try:
        await bot.refund_star_payment(user_id=row["user_id"], telegram_payment_charge_id=charge_id)
    except Exception as e:  # noqa: BLE001
        log.exception("Возврат не удался")
        await message.answer(f"❌ Telegram не вернул звёзды: {esc(type(e).__name__)}")
        return
    await db.revoke_payment(charge_id)
    await message.answer(f"↩️ Возвращено {row['stars']} ⭐, Premium пользователя {row['user_id']} сокращён.")
