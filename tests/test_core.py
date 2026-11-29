import asyncio
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from PIL import Image

from ai import compress_image, parse_result, scale_to_weight
from config import Config
from db import Database
from formatting import format_result, format_today, progress_bar


def make_cfg(**over):
    base = dict(bot_token="t", anthropic_api_key="k", model="claude-haiku-5-5", escalation_model="",
                compare_models=("claude-haiku-5-5",), confidence_threshold=0.55, daily_limit=5,
                premium_daily_limit=50, admin_ids=frozenset(), allowed_ids=frozenset(),
                database_url="postgresql://x", timezone="UTC", image_max_side=1024, support_contact="")
    return Config(**{**base, **over})


GOOD = """Вот ответ:
{"is_food": true, "dish": "Паста <b>", "items": [
 {"name": "Паста", "grams": 200, "kcal": 300, "protein": 10, "fat": 5, "carbs": 55},
 {"name": "Соус", "grams": 50, "kcal": 100, "protein": 2, "fat": 8, "carbs": 4}],
 "confidence": 0.8, "comment": "ок"}"""


def test_parse_and_totals():
    r = parse_result(GOOD)
    assert r["is_food"] and len(r["items"]) == 2
    assert r["total"]["kcal"] == 400 and r["total"]["grams"] == 250


def test_parse_garbage_values_are_clamped():
    r = parse_result('{"is_food": true, "dish": "x", "items": [{"name": "a", "grams": "abc", "kcal": 999999}], "confidence": 7}')
    assert r["items"][0]["grams"] == 0 and r["items"][0]["kcal"] == 5000 and r["confidence"] == 1


def test_not_food_and_no_json():
    assert not parse_result('{"is_food": false, "items": []}')["is_food"]
    with pytest.raises(ValueError):
        parse_result("нет json")


def test_scale_to_weight():
    r = scale_to_weight(parse_result(GOOD), 500)
    assert round(r["total"]["grams"]) == 500 and round(r["total"]["kcal"]) == 800


def test_html_is_escaped():
    assert "<b>" not in format_result(parse_result(GOOD)).split("🔎")[1].split("\n")[0].replace("<b>", "", 1).replace("</b>", "", 1)


def test_progress_bar():
    assert progress_bar(1000, 2000).startswith("█████░░░░░")
    assert "⚠️" in progress_bar(3000, 2000)


def test_compress_image():
    buf = io.BytesIO()
    Image.new("RGB", (3000, 2000), "red").save(buf, "PNG")
    out = Image.open(io.BytesIO(compress_image(buf.getvalue(), 1024)))
    assert max(out.size) == 1024 and out.format == "JPEG"


TEST_DSN = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(not TEST_DSN, reason="нужен TEST_DATABASE_URL (пустая тестовая база Postgres)")
def test_db_flow():
    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        async with db.pool.acquire() as c:
            await c.execute("TRUNCATE users, analyses, entries, usage RESTART IDENTITY")
        big_id = 9_000_000_000  # Telegram ID не влезает в int32
        await db.ensure_user(big_id)
        assert await db.get_goal(big_id) == 2000
        await db.set_goal(big_id, 1800)
        assert await db.get_goal(big_id) == 1800

        aid = await db.save_analysis(big_id, "fid", parse_result(GOOD))
        assert await db.get_analysis(2, aid) is None  # чужой разбор недоступен
        got = await db.get_analysis(big_id, aid)
        assert got["data"]["dish"] == "Паста <b>" and got["saved"] is False

        scaled = scale_to_weight(got["data"], 500)
        await db.update_analysis(aid, scaled)
        assert round((await db.get_analysis(big_id, aid))["data"]["total"]["grams"]) == 500

        assert await db.add_entry_from_analysis(big_id, aid, "2026-01-01") is True
        assert await db.add_entry_from_analysis(big_id, aid, "2026-01-01") is False  # без дублей
        # параллельные нажатия «Добавить» не создают дубликатов
        aid2 = await db.save_analysis(big_id, None, parse_result(GOOD))
        res = await asyncio.gather(*[db.add_entry_from_analysis(big_id, aid2, "2026-01-01") for _ in range(5)])
        assert sum(res) == 1

        rows = await db.day_entries(big_id, "2026-01-01")
        assert len(rows) == 2 and rows[0]["kcal"] == 800
        assert "800" in format_today(rows, 1800)
        assert (await db.kcal_by_days(big_id, ["2026-01-01", "2026-01-02"]))["2026-01-01"] == 1200

        assert await db.delete_last_entry(big_id, "2026-01-01") is True
        assert await db.clear_day(big_id, "2026-01-01") == 1
        assert await db.delete_last_entry(big_id, "2026-01-01") is False

        await db.add_usage(big_id, "2026-01-01"); await db.add_usage(big_id, "2026-01-01")
        assert await db.get_usage(big_id, "2026-01-01") == 2
        await db.delete_analysis(big_id, aid)
        assert await db.get_analysis(big_id, aid) is None
        await db.close()

    asyncio.run(run())


def test_ask_disables_thinking_for_haiku_and_has_room_for_answer():
    from types import SimpleNamespace as NS
    from ai import AIClient

    cfg = make_cfg()
    calls = []

    async def fake_create(**kw):
        calls.append(kw)
        return NS(stop_reason="end_turn", content=[NS(type="text", text=GOOD)])

    ai = AIClient(cfg)
    ai.client = NS(messages=NS(create=fake_create))
    r = asyncio.run(ai.analyze(text="борщ"))
    assert r["is_food"] and r["model"] == "claude-haiku-5-5"
    assert calls[0]["max_tokens"] >= 4096
    assert calls[0]["extra_body"]["thinking"] == {"type": "disabled"}
    assert calls[0]["extra_body"]["output_config"] == {"effort": "low"}


def test_estimate_cost():
    from ai import estimate_cost
    assert abs(estimate_cost("claude-haiku-5-5", 1_000_000, 1_000_000) - 0.60) < 1e-9
    assert abs(estimate_cost("claude-sonnet-5-5", 1_000_000, 0) - 2.0) < 1e-9
    assert estimate_cost("unknown", 1000, 1000) == 0.0


def test_compare_collects_errors_and_formats():
    from types import SimpleNamespace as NS
    from ai import AIClient
    from formatting import format_compare

    cfg = make_cfg(escalation_model="claude-sonnet-5-5", compare_models=("claude-haiku-5-5", "claude-sonnet-5-5"))

    async def fake_create(**kw):
        if kw["model"] == "claude-sonnet-5-5":
            raise RuntimeError("boom")
        return NS(stop_reason="end_turn", content=[NS(type="text", text=GOOD)],
                  usage=NS(input_tokens=1000, output_tokens=200))

    ai = AIClient(cfg)
    ai.client = NS(messages=NS(create=fake_create))
    models = list(cfg.compare_models)
    results = asyncio.run(ai.compare(models, b"x", None))
    assert results[0]["cost"] > 0 and results[0]["latency"] >= 0
    assert isinstance(results[1], RuntimeError)
    text = format_compare(500, models, results)
    assert "-20%" in text and "RuntimeError" in text  # 400 против 500


@pytest.mark.skipif(not TEST_DSN, reason="нужен TEST_DATABASE_URL")
def test_bench_stats():
    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        async with db.pool.acquire() as c:
            await c.execute("TRUNCATE benchmarks")
        await db.add_benchmark(1, "a", 500, 450, 1.0, 0.001)   # -10%
        await db.add_benchmark(1, "a", 400, 520, 2.0, 0.001)   # +30%
        await db.add_benchmark(1, "b", 500, 500, 5.0, 0.01)    # 0%
        rows = {r["model"]: r for r in await db.bench_stats(1)}
        assert rows["a"]["n"] == 2 and round(rows["a"]["mape"]) == 20 and round(rows["a"]["within20"]) == 50
        assert round(rows["b"]["mape"]) == 0 and round(rows["b"]["bias"]) == 0
        assert [r["model"] for r in await db.bench_stats(1)][0] == "b"  # лучшие сверху
        assert await db.clear_benchmarks(1) == 3
        await db.close()

    asyncio.run(run())


def test_plans_savings():
    from premium import PLANS, per_month, savings_percent, savings_stars
    m1, m3, y1 = PLANS
    assert (m1.stars, m3.stars, y1.stars) == (100, 250, 500)
    assert (savings_stars(m1), savings_stars(m3), savings_stars(y1)) == (0, 50, 700)
    assert (savings_percent(m3), savings_percent(y1)) == (17, 58)
    assert (per_month(m1), per_month(m3), per_month(y1)) == (100, 83, 42)


@pytest.mark.skipif(not TEST_DSN, reason="нужен TEST_DATABASE_URL")
def test_premium_db():
    from datetime import datetime, timedelta, timezone

    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        async with db.pool.acquire() as c:
            await c.execute("TRUNCATE users, payments")
        uid = 9_000_000_001
        assert await db.get_premium_until(uid) is None

        u1 = await db.add_payment(uid, "m1", 30, 100, "chg-1")
        assert abs((u1 - datetime.now(timezone.utc)) - timedelta(days=30)) < timedelta(minutes=1)
        assert await db.add_payment(uid, "m1", 30, 100, "chg-1") is None  # повторная доставка
        u2 = await db.add_payment(uid, "m3", 90, 250, "chg-2")             # срок складывается
        assert abs((u2 - u1) - timedelta(days=90)) < timedelta(seconds=5)
        assert await db.get_premium_until(uid) is not None

        assert await db.revoke_payment("chg-2") is True
        assert await db.revoke_payment("chg-2") is False
        assert abs((await db.get_premium_until(uid) - u1)) < timedelta(seconds=5)

        g = await db.grant_premium(uid + 1, 7)
        assert g > datetime.now(timezone.utc)
        async with db.pool.acquire() as c:
            await c.execute("UPDATE users SET premium_until = now() - interval '1 day'")
        assert await db.get_premium_until(uid) is None  # истёк
        await db.close()

    asyncio.run(run())
