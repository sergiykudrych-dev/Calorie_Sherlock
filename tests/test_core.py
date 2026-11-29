import asyncio
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest
from PIL import Image

from ai import compress_image, parse_result, scale_to_weight
from db import Database
from formatting import format_result, format_today, progress_bar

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


def test_db_flow(tmp_path):
    async def run():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        await db.ensure_user(1)
        assert await db.get_goal(1) == 2000
        await db.set_goal(1, 1800)
        assert await db.get_goal(1) == 1800

        aid = await db.save_analysis(1, "fid", parse_result(GOOD))
        assert await db.get_analysis(2, aid) is None  # чужой разбор недоступен
        assert await db.add_entry_from_analysis(1, aid, "2026-01-01") is True
        assert await db.add_entry_from_analysis(1, aid, "2026-01-01") is False  # без дублей

        rows = await db.day_entries(1, "2026-01-01")
        assert len(rows) == 1 and rows[0]["kcal"] == 400
        assert "400" in format_today(rows, 1800)
        assert (await db.kcal_by_days(1, ["2026-01-01"]))["2026-01-01"] == 400

        assert await db.delete_last_entry(1, "2026-01-01") is True
        assert await db.clear_day(1, "2026-01-01") == 0

        await db.add_usage(1, "d"); await db.add_usage(1, "d")
        assert await db.get_usage(1, "d") == 2
        await db.close()

    asyncio.run(run())


def test_ask_disables_thinking_for_haiku_and_has_room_for_answer():
    from types import SimpleNamespace as NS
    from ai import AIClient
    from config import Config

    cfg = Config("t", "k", "claude-haiku-5-5", "", 0.55, 20, frozenset(), frozenset(), "x.db", "UTC", 1024)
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
