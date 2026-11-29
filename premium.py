"""Тарифы Premium (Telegram Stars) и расчёт выгоды."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    id: str
    title: str
    months: int
    days: int
    stars: int


PLANS = (
    Plan("m1", "1 месяц", 1, 30, 100),
    Plan("m3", "3 месяца", 3, 90, 250),
    Plan("y1", "Год", 12, 365, 500),
)
MONTHLY_STARS = PLANS[0].stars


def get_plan(plan_id: str) -> Plan | None:
    return next((p for p in PLANS if p.id == plan_id), None)


def full_price(plan: Plan) -> int:
    """Сколько стоили бы те же месяцы по месячному тарифу."""
    return plan.months * MONTHLY_STARS


def savings_stars(plan: Plan) -> int:
    return full_price(plan) - plan.stars


def savings_percent(plan: Plan) -> int:
    return round(savings_stars(plan) / full_price(plan) * 100)


def per_month(plan: Plan) -> int:
    return round(plan.stars / plan.months)
