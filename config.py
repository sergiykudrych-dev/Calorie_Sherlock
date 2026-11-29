"""Настройки бота: всё берётся из переменных окружения (см. .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _parse_ids(raw: str) -> frozenset[int]:
    out: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return frozenset(out)


@dataclass(frozen=True)
class Config:
    bot_token: str
    anthropic_api_key: str
    model: str
    escalation_model: str
    compare_models: tuple[str, ...]
    escalation_mode: str
    confidence_threshold: float
    daily_limit: int
    premium_daily_limit: int
    admin_ids: frozenset[int]
    allowed_ids: frozenset[int]
    database_url: str
    timezone: str
    image_max_side: int
    support_contact: str
    web_url: str = ""      # публичный https-адрес мини-приложения, пусто = выключено
    web_port: int = 0


def _web_url() -> str:
    """Адрес мини-приложения: WEB_URL или домен Railway (Settings → Networking → Generate Domain)."""
    url = os.getenv("WEB_URL", "").strip().rstrip("/")
    if not url and os.getenv("RAILWAY_PUBLIC_DOMAIN"):
        url = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"].strip()
    return url if url.startswith("https://") else ""


def load_config() -> Config:
    missing = [k for k in ("BOT_TOKEN", "ANTHROPIC_API_KEY", "DATABASE_URL") if not os.getenv(k)]
    if missing:
        raise RuntimeError(
            "Не заданы переменные окружения: " + ", ".join(missing)
            + ". Локально — скопируйте .env.example в .env. На Railway — добавьте их в Variables "
            "(для DATABASE_URL: + New → Database → PostgreSQL и в Variables воркера "
            "значение ${{Postgres.DATABASE_URL}})."
        )
    model = os.getenv("AI_MODEL", "claude-haiku-5-5")
    escalation = os.getenv("AI_ESCALATION_MODEL", "claude-sonnet-5-5")
    default_compare = ",".join(m for m in (model, escalation) if m)
    compare = tuple(dict.fromkeys(
        m.strip() for m in os.getenv("COMPARE_MODELS", default_compare).split(",") if m.strip()
    ))
    mode = os.getenv("ESCALATION_MODE", "premium").strip().lower()
    if mode not in ("premium", "all", "off"):
        mode = "premium"
    admins = _parse_ids(os.getenv("ADMIN_IDS", ""))
    allowed = _parse_ids(os.getenv("ALLOWED_IDS", ""))
    return Config(
        bot_token=os.environ["BOT_TOKEN"],
        anthropic_api_key=os.environ["ANTHROPIC_API_KEY"],
        model=model,
        # Модель посильнее: подключается, только если уверенность основной ниже порога.
        # Пустое значение отключает эскалацию.
        escalation_model=escalation,
        compare_models=compare,
        escalation_mode=mode,
        confidence_threshold=float(os.getenv("CONFIDENCE_THRESHOLD", "0.55")),
        daily_limit=int(os.getenv("DAILY_LIMIT", "5")),
        premium_daily_limit=int(os.getenv("PREMIUM_DAILY_LIMIT", "50")),
        admin_ids=admins,
        # Если список непустой, бот отвечает только этим людям (и админам).
        allowed_ids=(allowed | admins) if allowed else frozenset(),
        database_url=os.environ["DATABASE_URL"],
        timezone=os.getenv("TZ_NAME", "UTC"),
        image_max_side=int(os.getenv("IMAGE_MAX_SIDE", "1024")),
        support_contact=os.getenv("SUPPORT_CONTACT", "").strip(),
        web_url=_web_url(),
        web_port=int(os.getenv("PORT", "0") or 0) or (8080 if _web_url() else 0),  # 8080 — порт по умолчанию
    )


def today_str(tz_name: str) -> str:
    return datetime.now(ZoneInfo(tz_name)).date().isoformat()
