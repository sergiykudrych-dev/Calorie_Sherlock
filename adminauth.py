"""Подписанный токен админа для мини-приложения, открытого с нижней кнопки.

С кнопки обычной клавиатуры Telegram не передаёт initData, поэтому бот кладёт в адрес кнопки
токен «id.время.подпись» (HMAC от токена бота). Токен действует неделю, потом достаточно нажать «Админ» снова.
"""
from __future__ import annotations

import hashlib
import hmac
import time

TOKEN_MAX_AGE = 7 * 24 * 3600


def _sig(bot_token: str, uid: int, ts: int) -> str:
    return hmac.new(bot_token.encode(), f"admin:{uid}:{ts}".encode(), hashlib.sha256).hexdigest()[:40]


def make_admin_token(uid: int, bot_token: str, now: float | None = None) -> str:
    ts = int(now if now is not None else time.time())
    return f"{uid}.{ts}.{_sig(bot_token, uid, ts)}"


def verify_admin_token(token: str, bot_token: str, now: float | None = None, max_age: int = TOKEN_MAX_AGE) -> int | None:
    """-> id админа, если подпись верна и срок не вышел."""
    try:
        uid_s, ts_s, sig = str(token).split(".")
        uid, ts = int(uid_s), int(ts_s)
    except ValueError:
        return None
    if not hmac.compare_digest(sig, _sig(bot_token, uid, ts)):
        return None
    t = now if now is not None else time.time()
    return uid if 0 <= t - ts <= max_age else None
