"""Тарифы Premium (Telegram Stars): цены по умолчанию, переопределение из базы и расчёт выгоды."""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Plan:
    id: str
    title: str
    months: int
    days: int
    stars: int


# Цены по умолчанию. Админ меняет их командой /prices — значения хранятся в базе.
DEFAULT_PLANS = (
    Plan("m1", "1 месяц", 1, 30, 100),
    Plan("m3", "3 месяца", 3, 90, 250),
    Plan("y1", "Год", 12, 365, 500),
)
PLANS = DEFAULT_PLANS  # обратная совместимость
MIN_STARS, MAX_STARS = 1, 10000  # допустимая сумма инвойса в Telegram Stars


def with_prices(prices: dict[str, int]) -> tuple[Plan, ...]:
    """Тарифы с ценами из базы поверх значений по умолчанию."""
    return tuple(replace(p, stars=prices.get(p.id, p.stars)) for p in DEFAULT_PLANS)


def default_plan(plan_id: str) -> Plan | None:
    return next((p for p in DEFAULT_PLANS if p.id == plan_id), None)


def get_plan(plans, plan_id: str) -> Plan | None:
    return next((p for p in plans if p.id == plan_id), None)


def full_price(plan: Plan, plans) -> int:
    """Сколько стоили бы те же месяцы по цене месячного тарифа."""
    return plan.months * plans[0].stars


def savings_stars(plan: Plan, plans) -> int:
    return full_price(plan, plans) - plan.stars


def savings_percent(plan: Plan, plans) -> int:
    full = full_price(plan, plans)
    return round(savings_stars(plan, plans) / full * 100) if full else 0


def per_month(plan: Plan) -> int:
    return round(plan.stars / plan.months)


def make_payload(plan: Plan, user_id: int) -> str:
    """payload инвойса: тариф, покупатель и цена на момент создания счёта."""
    return f"premium:{plan.id}:{user_id}:{plan.stars}"


def parse_payload(payload: str | None) -> tuple[Plan, str, int | None] | None:
    """-> (тариф по умолчанию, id покупателя, цена из счёта | None для старого формата)."""
    parts = (payload or "").split(":")
    if parts[0] != "premium" or len(parts) not in (3, 4):
        return None
    plan = default_plan(parts[1])
    if not plan:
        return None
    stars = None
    if len(parts) == 4:
        if not parts[3].isdigit() or not MIN_STARS <= int(parts[3]) <= MAX_STARS:
            return None
        stars = int(parts[3])
    return plan, parts[2], stars
