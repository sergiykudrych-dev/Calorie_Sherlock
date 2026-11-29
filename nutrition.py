"""Расчёт суточной нормы калорий по формуле Миффлина — Сан-Жеора."""
from __future__ import annotations

# (подпись кнопки, множитель к основному обмену)
ACTIVITY_LEVELS = [
    ("🪑 Сидячая: почти нет движения", 1.2),
    ("🚶 Лёгкая: 1–3 тренировки в неделю", 1.375),
    ("🏃 Средняя: 3–5 тренировок в неделю", 1.55),
    ("🏋️ Высокая: 6–7 тренировок в неделю", 1.725),
    ("🔥 Очень высокая: тяжёлый труд или 2 тренировки в день", 1.9),
]
ACTIVITY = ACTIVITY_LEVELS[1][1]
MIN_KCAL = 1200           # ниже не предлагаем даже для похудения


def bmr(sex: str, age: int, weight: float, height: float) -> float:
    """Основной обмен (ккал в покое). sex: 'm' или 'f'."""
    return 10 * weight + 6.25 * height - 5 * age + (5 if sex == "m" else -161)


def targets(sex: str, age: int, weight: float, height: float, activity: float = ACTIVITY) -> dict[str, int]:
    """Обмен, поддержание веса, цели для похудения и набора (округлено до 10 ккал)."""
    base = bmr(sex, age, weight, height)
    keep = base * activity

    def r(x: float) -> int:
        return max(MIN_KCAL, int(round(x / 10.0)) * 10)

    return {"bmr": r(base), "keep": r(keep), "lose": r(keep * 0.85), "gain": r(keep * 1.10)}


def parse_number(text: str, lo: float, hi: float) -> float | None:
    """'72,5 кг' -> 72.5; None, если не число или вне границ."""
    import re
    m = re.search(r"\d+(?:[.,]\d+)?", text or "")
    if not m:
        return None
    v = float(m.group().replace(",", "."))
    return v if lo <= v <= hi else None
