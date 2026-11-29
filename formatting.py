"""Красивое оформление сообщений (HTML для Telegram)."""
from __future__ import annotations

import html
from datetime import date, timedelta

from recipe import per_100g, per_100g_raw, per_portion, weight_change_percent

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
    "🍳 «Рецепт» — продукты с граммами (текстом или фото): посчитаю всё блюдо, калории на 100 г готового и ужарку\n"
    "⚖️ «Указать вес» — пересчитаю под реальную порцию\n"
    "✏️ «Исправить» — подскажи, что это на самом деле\n"
    "✅ «Добавить в дневник» — запишу в сегодняшний итог\n\n"
    "<b>Команды</b>\n"
    "/today — итог за сегодня\n"
    "/week — последние 7 дней\n"
    "/goal — дневная цель по калориям\n/recipe — посчитать рецепт (итого и на 100 г)\n/premium — больше разборов в день за ⭐\n/paysupport — вопросы по оплате\n"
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


def format_recipe(r: dict) -> str:
    t = r["total"]
    p100 = per_100g(r)
    raw100 = per_100g_raw(r)
    change = weight_change_percent(r)
    if abs(change) < 3:
        note = ""
    elif change < 0:
        note = f" (ужарка −{-change:.0f}%)"
    else:
        note = f" (привес +{change:.0f}%)"
    src = "твой вес" if r["cooked_source"] == "user" else "оценка"
    lines = [
        f"🍳 <b>{esc(r['dish'])}</b>",
        f"Сырых продуктов: {r['raw_grams']:.0f} г → готового: <b>{r['cooked_grams']:.0f} г</b>{note} · {src}",
        "",
        f"🔥 Всего: <b>{t['kcal']:.0f} ккал</b>",
        f"🥩 Б {t['protein']:.0f} · 🧈 Ж {t['fat']:.0f} · 🍞 У {t['carbs']:.0f}",
        "",
        "📏 <b>На 100 г готового:</b>",
        f"🔥 <b>{p100['kcal']:.0f} ккал</b> · Б {p100['protein']:.1f} · Ж {p100['fat']:.1f} · У {p100['carbs']:.1f}",
        f"<i>На 100 г сырых: {raw100['kcal']:.0f} ккал</i>",
    ]
    port = per_portion(r)
    if port:
        lines += [
            "",
            f"🍽 <b>Порция (1 из {r['servings']}, ~{port['grams']:.0f} г):</b>",
            f"🔥 {port['kcal']:.0f} ккал · Б {port['protein']:.0f} · Ж {port['fat']:.0f} · У {port['carbs']:.0f}",
        ]
    lines += ["", "<b>Состав:</b>"]
    for i in r["ingredients"]:
        mark = "≈" if i["assumed"] else ""
        lines.append(f"• {esc(i['name'])} — {mark}{i['grams']:.0f} г · {i['kcal']:.0f} ккал")
    if r["cooked_source"] != "user":
        lines += ["", "⚠️ Вес готового — оценка. Взвесь блюдо и нажми «⚖️ Вес готового»: так точнее."]
    if any(i["assumed"] for i in r["ingredients"]):
        lines.append("≈ — вес не был указан, оценён примерно.")
    if r.get("comment"):
        lines.append(f"💬 <i>{esc(r['comment'])}</i>")
    return "\n".join(lines)


def format_stats(s: dict) -> str:
    u, a, p = s["users"], s["usage"], s["payments"]
    names = {"m1": "1 месяц", "m3": "3 месяца", "y1": "Год"}
    lines = [
        "📈 <b>Статистика</b>", "",
        f"👥 Пользователей: <b>{u['total']}</b> (+{u['d1']} за сутки, +{u['d7']} за 7 дней)",
        f"🔥 Активны: сегодня <b>{a['u_today']}</b> · 7 дней {a['u_7']} · 30 дней {a['u_30']}",
        f"⭐ Premium сейчас: <b>{u['premium']}</b>",
        f"🍽 Разборов: сегодня <b>{a['a_today']}</b> · 7 дней {a['a_7']} · 30 дней {a['a_30']}", "",
        f"💰 Доход за 30 дней: <b>{p['stars_30']} ⭐</b> (≈ ${p['stars_30'] * 0.013:.2f}), оплат {p['n_30']}",
        f"💰 За всё время: <b>{p['stars']} ⭐</b> (≈ ${p['stars'] * 0.013:.2f}), оплат {p['n']}",
    ]
    for x in s["plans"]:
        lines.append(f"   • {names.get(x['plan'], x['plan'])}: {x['n']} шт · {x['stars']} ⭐")
    lines += ["", "Доллары примерные: ≈ $0,013 за звезду."]
    return "\n".join(lines)
