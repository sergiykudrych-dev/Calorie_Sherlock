# 🕵️ Calorie Sherlock

Telegram-бот: присылаешь фото еды (или описание словами) — получаешь блюдо, вес, калории и БЖУ, можешь уточнить вес, исправить блюдо и вести дневник питания.

## Возможности
- 📸 Анализ фото и текстового описания через Claude (по умолчанию дешёвый Haiku 5.5)
- 🔁 Если модель не уверена, запрос автоматически повторяется на более сильной модели
- ⚖️ «Указать вес», ✏️ «Исправить», ✅ «Добавить в дневник», 🗑 «Отмена»
- 📊 `/today` — итог дня с прогресс-баром, `/week` — 7 дней, `/goal` — дневная цель
- 🔒 Лимит разборов на человека, закрытый режим по списку ID
- 💾 PostgreSQL: дневник, цели и лимиты переживают перезапуски и деплои

## Быстрый старт локально
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # впиши BOT_TOKEN, ANTHROPIC_API_KEY и DATABASE_URL
# локальная база (нужен Docker):
docker run -d --name sherlock-db -e POSTGRES_PASSWORD=pass -e POSTGRES_DB=sherlock -p 5432:5432 postgres:16
# DATABASE_URL=postgresql://postgres:pass@localhost:5432/sherlock
python main.py
```

## Деплой на Railway
1. Railway → **New Project → Deploy from GitHub repo** → выбери этот репозиторий.
2. Вкладка **Variables**: добавь `BOT_TOKEN`, `ANTHROPIC_API_KEY`, при желании `TZ_NAME`, `ADMIN_IDS`, `ALLOWED_IDS`, `DAILY_LIMIT`.
3. Добавь базу: в проекте **+ New → Database → PostgreSQL**. Затем в сервисе бота (**Variables → New Variable**) создай `DATABASE_URL` со значением `${{Postgres.DATABASE_URL}}` (так Railway подставит адрес базы). Таблицы создаются автоматически при первом запуске.
4. Домен не нужен: бот работает через long polling. Команда запуска берётся из `Procfile` (`python main.py`).
5. В **Settings → Usage limits** поставь лимит расходов.

Каждый push в `main` обновляет бота автоматически.

## Структура
| Файл | Что делает |
|---|---|
| `main.py` | обработчики команд, кнопок, фото и диалогов |
| `ai.py` | промпт, вызов Claude, разбор и пересчёт ответа |
| `db.py` | PostgreSQL (asyncpg): дневник, цели, лимиты |
| `keyboards.py` | кнопки |
| `formatting.py` | оформление сообщений и тексты |
| `config.py` | переменные окружения |
| `tests/` | тесты без обращения к сети |

## Тесты
```bash
pip install pytest && pytest -q
# тесты базы нужны пустую тестовую БД Postgres:
TEST_DATABASE_URL=postgresql://postgres:pass@localhost:5432/sherlock_test pytest -q
```
Без `TEST_DATABASE_URL` тесты базы пропускаются.

## Как сменить нейросеть
Вся работа с моделью в `ai.py` (метод `AIClient._ask`). Чтобы подключить Gemini или GPT, замените этот метод: он должен принять фото/текст и вернуть строку с JSON в том же формате, остальной код менять не нужно.

> Оценка калорий по фото примерная (обычно ±20–30%) и не заменяет совет врача.

## Сравнение моделей (для админов)
Чтобы выбрать модель по точности и цене на своих фото, добавь свой Telegram ID в `ADMIN_IDS` и:
1. Пришли боту фото еды с подписью `/compare 650`, где 650 — правильные калории (например, с этикетки или из кулинарных весов).
2. Бот прогонит снимок через все модели из `COMPARE_MODELS` (по умолчанию `AI_MODEL` и `AI_ESCALATION_MODEL`) и покажет калории, ошибку в %, время и цену.
3. `/benchstats` — сводка по всем снимкам: средняя ошибка, доля попаданий в ±20%, смещение, цена за фото. `/benchreset` — очистить статистику.

Нужно хотя бы 10–15 снимков, чтобы цифры что-то значили.
