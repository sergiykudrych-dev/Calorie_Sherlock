"""Красивое оформление сообщений (HTML для Telegram)."""
from __future__ import annotations

import html
from datetime import date, timedelta

WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def esc(value: object) -> str:
    return html.escape(str(value))


def progress_bar(value: float, goal: float, width: int = 10) -> str:
    ratio = value / goal if goal else 0
    filled = min(width, round(ratio * width))
    bar = "█" * filled + "░" * (width - filled)
    warn = " ⚠️" if ratio > 1 else ""
    return f"{bar} {ratio * 100:.0f}%{warn}"


def confidence_label(conf: float) -> str:
    if conf >= 0.75:
        return "🟢 высокая"
    if conf >= 0.5:
        return "🟡 средняя"
    return "🔴 низкая — лучше уточни вес"


def format_result(result: dict) -> str:
    t = result["total"]
    lines = [
        f"🔎 <b>{esc(result['dish'])}</b>",
        f"⚖️ ~{t['grams']:.0f} г",
        "",
        f"🔥 <b>{t['kcal']:.0f} ккал</b>",
        f"🥩 Б {t['protein']:.0f} · 🧈 Ж {t['fat']:.0f} · 🍞 У {t['carbs']:.0f}",
    ]
    if len(result["items"]) > 1:
        lines.append("")
        for it in result["items"]:
            lines.append(f"• {esc(it['name'])} — {it['grams']:.0f} г · {it['kcal']:.0f} ккал")
    lines += ["", f"🎯 Уверенность: {confidence_label(result['confidence'])}"]
    if result.get("comment"):
        lines.append(f"💬 <i>{esc(result['comment'])}</i>")
    lines += ["", "<i>Оценка примерная, не медицинская рекомендация.</i>"]
    return "\n".join(lines)


def format_today(entries, goal: int) -> str:
    if not entries:
        return "📊 <b>Сегодня</b>\n\nПока пусто. Пришли фото еды 📸 — и я всё посчитаю."
    kcal = sum(e["kcal"] for e in entries)
    protein = sum(e["protein"] for e in entries)
    fat = sum(e["fat"] for e in entries)
    carbs = sum(e["carbs"] for e in entries)
    lines = ["📊 <b>Сегодня</b>", ""]
    for i, e in enumerate(entries, 1):
        lines.append(f"{i}. {esc(e['dish'])} — {e['kcal']:.0f} ккал")
    left = goal - kcal
    lines += [
        "",
        f"🔥 <b>{kcal:.0f} / {goal} ккал</b>",
        progress_bar(kcal, goal),
        f"🥩 Б {protein:.0f} · 🧈 Ж {fat:.0f} · 🍞 У {carbs:.0f}",
        "",
        f"Осталось: <b>{left:.0f} ккал</b>" if left >= 0 else f"Выше цели на <b>{-left:.0f} ккал</b>",
    ]
    return "\n".join(lines)


def format_week(days: list[str], by_day: dict[str, float], goal: int) -> str:
    lines = ["📅 <b>Последние 7 дней</b>", ""]
    total = 0.0
    counted = 0
    for d in days:
        kcal = by_day.get(d, 0.0)
        wd = WEEKDAYS[date.fromisoformat(d).weekday()]
        bar = progress_bar(kcal, goal, 8).split(" ")[0] if kcal else "░" * 8
        lines.append(f"{wd}  {bar}  {kcal:.0f}")
        if kcal:
            total += kcal
            counted += 1
    if counted:
        lines += ["", f"В среднем: <b>{total / counted:.0f} ккал</b> в день (цель {goal})"]
    else:
        lines += ["", "Записей пока нет."]
    return "\n".join(lines)


def last_days(today: str, n: int = 7) -> list[str]:
    d = date.fromisoformat(today)
    return [(d - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


WELCOME = (
    "👋 Привет! Я <b>Calorie Sherlock</b> 🕵️\n\n"
    "Пришли фото еды — я определю блюдо, вес порции, калории и БЖУ.\n"
    "Можно и словами: «2 яйца и тост с маслом».\n\n"
    "📌 Чем точнее вес, тем точнее результат — после разбора нажми «⚖️ Указать вес»."
)

HELP = (
    "❓ <b>Как пользоваться</b>\n\n"
    "📸 Отправь фото еды (можно с подписью: «без соуса», «большая порция»)\n"
    "⌨️ Или опиши блюдо текстом\n"
    "⚖️ «Указать вес» — пересчитаю под реальную порцию\n"
    "✏️ «Исправить» — подскажи, что это на самом деле\n"
    "✅ «Добавить в дневник» — запишу в сегодняшний итог\n\n"
    "<b>Команды</b>\n"
    "/today — итог за сегодня\n"
    "/week — последние 7 дней\n"
    "/goal — дневная цель по калориям\n/premium — больше разборов в день за ⭐\n/paysupport — вопросы по оплате\n"
    "/cancel — отменить текущее действие\n\n"
    "<i>Оценка по фото примерная (обычно ±20–30%) и не заменяет совет врача.</i>"
)


def format_compare(true_kcal: float | None, models: list[str], results: list) -> str:
    lines = ["🧪 <b>Сравнение моделей</b>"]
    if true_kcal:
        lines.append(f"Правильный ответ: <b>{true_kcal:.0f} ккал</b>")
    lines.append("")
    for model, r in zip(models, results):
        if isinstance(r, Exception):
            lines.append(f"• <b>{esc(model)}</b> — ❌ {esc(type(r).__name__)}")
            continue
        if not r["is_food"]:
            lines.append(f"• <b>{esc(model)}</b> — еду не нашла · {r['latency']:.1f} с")
            continue
        kcal = r["total"]["kcal"]
        err = f" ({(kcal - true_kcal) / true_kcal * 100:+.0f}%)" if true_kcal else ""
        lines.append(
            f"• <b>{esc(model)}</b> — {kcal:.0f} ккал{err}\n"
            f"   {esc(r['dish'])} · {r['total']['grams']:.0f} г · {r['latency']:.1f} с · ${r['cost']:.4f}"
        )
    if not true_kcal:
        lines += ["", "<i>Чтобы копить статистику, добавь к подписи правильные ккал: «/compare 650».</i>"]
    return "\n".join(lines)


def format_bench_stats(rows) -> str:
    if not rows:
        return "🧪 Статистики пока нет. Пришли фото с подписью «/compare 650» (правильные ккал)."
    lines = ["🧪 <b>Точность моделей</b>", ""]
    for r in rows:
        lines.append(
            f"<b>{esc(r['model'])}</b> · {r['n']} фото\n"
            f"   ошибка в среднем: <b>{r['mape']:.0f}%</b> ({r['mae']:.0f} ккал)\n"
            f"   в пределах ±20%: {r['within20']:.0f}% снимков\n"
            f"   смещение: {r['bias']:+.0f}% · {r['latency']:.1f} с · ${r['cost']:.4f} за фото"
        )
        lines.append("")
    lines.append("<i>Меньше ошибка — точнее. Смещение «−» = занижает калории. Нужно хотя бы 10–15 фото.</i>")
    return "\n".join(lines)
