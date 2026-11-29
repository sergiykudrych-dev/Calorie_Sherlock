"""Premium за Telegram Stars: меню тарифов, оплата, поддержка, админ-команды."""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery

from config import Config
from db import Database
from formatting import esc
from keyboards import BTN_PREMIUM, premium_kb
from premium import PLANS, get_plan, per_month, savings_percent, savings_stars

log = logging.getLogger("sherlock.pay")
router = Router()

ADMIN_ONLY = "🔒 Команда только для админов: добавь свой Telegram ID в переменную ADMIN_IDS."


def fmt_date(dt: datetime, tz: str) -> str:
    return dt.astimezone(ZoneInfo(tz)).strftime("%d.%m.%Y")


def premium_text(cfg: Config, until: datetime | None) -> str:
    lines = ["⭐ <b>Calorie Sherlock Premium</b>", ""]
    if until:
        lines += [f"✅ Premium активен до <b>{fmt_date(until, cfg.timezone)}</b>", ""]
    lines += [f"Вместо {cfg.daily_limit} разборов в день — <b>{cfg.premium_daily_limit}</b>.", ""]
    for p in PLANS:
        line = f"• <b>{p.title}</b> — {p.stars} ⭐"
        if p.months > 1:
            line += f"\n   выгода {savings_stars(p)} ⭐ (−{savings_percent(p)}%) · {per_month(p)} ⭐ в месяц"
        lines.append(line)
    lines += [
        "",
        "Оплата звёздами Telegram. Автопродления нет: при повторной покупке срок просто добавляется.",
    ]
    return "\n".join(lines)


async def send_premium_menu(message: Message, db: Database, cfg: Config, user_id: int) -> None:
    until = await db.get_premium_until(user_id)
    await message.answer(premium_text(cfg, until), reply_markup=premium_kb())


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
async def cb_buy(cb: CallbackQuery, cfg: Config) -> None:
    plan = get_plan(cb.data.split(":", 1)[1])
    if not plan:
        await cb.answer("Тариф не найден", show_alert=True)
        return
    await cb.message.answer_invoice(
        title=f"Premium — {plan.title}",
        description=f"{cfg.premium_daily_limit} разборов еды в день на срок: {plan.title}.",
        payload=f"premium:{plan.id}:{cb.from_user.id}",
        currency="XTR",  # Telegram Stars; provider_token для звёзд не нужен
        prices=[LabeledPrice(label=plan.title, amount=plan.stars)],
    )
    await cb.answer()


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery) -> None:
    """Telegram ждёт ответ не дольше 10 секунд, поэтому проверяем только то, что есть в самом запросе."""
    parts = (query.invoice_payload or "").split(":")
    plan = get_plan(parts[1]) if len(parts) == 3 and parts[0] == "premium" else None
    ok = bool(
        plan
        and query.currency == "XTR"
        and query.total_amount == plan.stars
        and parts[2] == str(query.from_user.id)
    )
    if ok:
        await query.answer(ok=True)
    else:
        log.warning("Отклонён pre_checkout: payload=%r amount=%s", query.invoice_payload, query.total_amount)
        await query.answer(ok=False, error_message="Не удалось проверить заказ. Открой /premium и попробуй снова.")


@router.message(F.successful_payment)
async def on_paid(message: Message, db: Database, cfg: Config) -> None:
    pay = message.successful_payment
    uid = message.from_user.id
    parts = (pay.invoice_payload or "").split(":")
    plan = get_plan(parts[1]) if len(parts) == 3 and parts[0] == "premium" else None
    if not plan or pay.currency != "XTR":
        log.error("Нераспознанный платёж: user=%s payload=%r charge=%s", uid, pay.invoice_payload,
                  pay.telegram_payment_charge_id)
        await message.answer("Платёж получен, но тариф не распознан. Напиши в поддержку: /paysupport")
        return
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


# ---- админам ----

@router.message(Command("grant"))
async def cmd_grant(message: Message, command: CommandObject, db: Database, cfg: Config) -> None:
    """/grant <user_id> <дней> — выдать Premium без оплаты."""
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    args = (command.args or "").split()
    if len(args) != 2 or not args[0].lstrip("-").isdigit() or not args[1].isdigit():
        await message.answer("Формат: /grant <user_id> <дней>")
        return
    until = await db.grant_premium(int(args[0]), int(args[1]))
    await message.answer(f"✅ Premium для {args[0]} до {fmt_date(until, cfg.timezone)}")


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
