"""Реферальная программа: ссылка t.me/<бот>?start=ref_<id>, бонус другу сразу, пригласившему — после первого разбора друга."""
from __future__ import annotations

import logging
from urllib.parse import quote

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from common import ref_days, ref_max
from config import Config
from db import Database
from formatting import WELCOME
from keyboards import invite_kb, main_menu

log = logging.getLogger("sherlock.ref")
router = Router()
ADMIN_ONLY = "Нет такой команды."


def share_text(friend_days: int) -> str:
    bonus = f" По моей ссылке +{friend_days} дн. Premium в подарок." if friend_days else ""
    return f"Бот, который считает калории по фото еды 📸 Попробуй!{bonus}"


async def gift_button(bot: Bot, db: Database, user_id: int) -> tuple[str, int] | None:
    """(ссылка для кнопки «Подарить другу», дней) или None, если программа выключена."""
    friend, _ = await ref_days(db)
    if friend <= 0:
        return None
    link = f"https://t.me/{(await bot.me()).username}?start=ref_{user_id}"
    text = (f"Дарю тебе {friend} дн. Premium в боте, который считает калории по фото еды 📸 "
            "Жми по ссылке, это бесплатно!")
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text)}", friend


async def invite_text(bot: Bot, db: Database, user_id: int) -> tuple[str, str] | None:
    friend, inviter = await ref_days(db)
    if friend <= 0 and inviter <= 0:
        return None
    link = f"https://t.me/{(await bot.me()).username}?start=ref_{user_id}"
    came, active = await db.ref_stats(user_id)
    lines = ["👥 <b>Пригласи друга</b>", ""]
    if friend:
        lines.append(f"🎁 Друг получит <b>+{friend} дн. Premium</b> сразу")
    if inviter:
        lines.append(f"⭐ Ты получишь <b>+{inviter} дн. Premium</b>, когда друг пришлёт первое фото")
    lines += ["", "Твоя ссылка:", link, "", f"Пришло: <b>{came}</b> · попробовали бота: <b>{active}</b>"]
    if inviter:
        lines.append(f"<i>Награды начисляются за первых {await ref_max(db)} друзей.</i>")
    return "\n".join(lines), link


async def send_invite(message: Message, bot: Bot, db: Database, user_id: int) -> None:
    data = await invite_text(bot, db, user_id)
    if not data:
        await message.answer("Реферальная программа сейчас отключена.")
        return
    text, link = data
    friend, _ = await ref_days(db)
    await message.answer(text, reply_markup=invite_kb(link, share_text(friend)), disable_web_page_preview=True)


@router.message(Command("invite"))
async def cmd_invite(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    await state.clear()
    await db.ensure_user(message.from_user.id)
    await send_invite(message, bot, db, message.from_user.id)


@router.callback_query(F.data == "invite")
async def cb_invite(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    await send_invite(cb.message, bot, db, cb.from_user.id)
    await cb.answer()


@router.message(Command("start", magic=F.args.startswith("ref_")))
async def cmd_start_ref(message: Message, command: CommandObject, state: FSMContext, bot: Bot,
                        db: Database, cfg: Config) -> None:
    """Человек пришёл по ссылке друга."""
    await state.clear()
    uid = message.from_user.id
    admin = uid in cfg.admin_ids
    raw = command.args[len("ref_"):]
    friend_days, _ = await ref_days(db)
    attached = False
    if raw.isdigit() and friend_days > 0:
        attached = await db.attach_referral(uid, int(raw))
    await db.ensure_user(uid)
    if attached:
        await db.grant_premium(uid, friend_days)
        await message.answer(
            f"🎁 Друг подарил тебе <b>{friend_days} дн. Premium</b>! Расчёт рецептов и больше разборов уже доступны.",
            reply_markup=main_menu(admin))
    await message.answer(WELCOME, reply_markup=main_menu(admin))


@router.message(Command("refset"))
async def cmd_refset(message: Message, command: CommandObject, db: Database, cfg: Config) -> None:
    """/refset <дней другу> <дней пригласившему> [за сколько друзей]; «0 0» выключает программу."""
    if message.from_user.id not in cfg.admin_ids:
        await message.answer(ADMIN_ONLY)
        return
    args = (command.args or "").split()
    ok = len(args) in (2, 3) and all(a.isdigit() for a in args) and int(args[0]) <= 365 and int(args[1]) <= 365 \
        and (len(args) == 2 or 1 <= int(args[2]) <= 1000)
    if not ok:
        f, i = await ref_days(db)
        await message.answer(f"Сейчас: другу {f} дн., пригласившему {i} дн., награды за первых {await ref_max(db)} друзей.\n"
                             "Изменить: /refset &lt;другу&gt; &lt;пригласившему&gt; [друзей]\n"
                             "Пример: /refset 3 3 10. «/refset 0 0» — выключить.")
        return
    await db.set_setting("ref:friend", args[0])
    await db.set_setting("ref:inviter", args[1])
    if len(args) == 3:
        await db.set_setting("ref:max", args[2])
    await message.answer(f"✅ Другу {args[0]} дн., пригласившему {args[1]} дн., награды за первых {await ref_max(db)} друзей.")


@router.message(Command("start", magic=F.args.startswith("ad_")))
async def cmd_start_ad(message: Message, command: CommandObject, state: FSMContext, db: Database,
                       cfg: Config) -> None:
    """Человек пришёл по рекламной ссылке: запоминаем источник и (если задано) даём бонус-дни."""
    await state.clear()
    uid = message.from_user.id
    admin = uid in cfg.admin_ids
    await db.ensure_user(uid)
    camp = await db.get_campaign(command.args[len("ad_"):])
    if camp and await db.set_source(uid, camp["tag"]) and camp["bonus_days"] > 0:
        await db.grant_premium(uid, camp["bonus_days"])
        await message.answer(
            f"🎁 Тебе <b>{camp['bonus_days']} дн. Premium</b> в подарок! Расчёт рецептов и больше разборов уже доступны.",
            reply_markup=main_menu(admin))
    await message.answer(WELCOME, reply_markup=main_menu(admin))
