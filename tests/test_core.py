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
                compare_models=("claude-haiku-5-5",), escalation_mode="premium", confidence_threshold=0.55, daily_limit=5,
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


def test_plans_savings_and_custom_prices():
    from premium import DEFAULT_PLANS, per_month, savings_percent, savings_stars, with_prices
    m1, m3, y1 = DEFAULT_PLANS
    assert (m1.stars, m3.stars, y1.stars) == (100, 250, 500)
    assert (savings_stars(m1, DEFAULT_PLANS), savings_stars(m3, DEFAULT_PLANS), savings_stars(y1, DEFAULT_PLANS)) == (0, 50, 700)
    assert (savings_percent(m3, DEFAULT_PLANS), savings_percent(y1, DEFAULT_PLANS)) == (17, 58)
    assert (per_month(m1), per_month(m3), per_month(y1)) == (100, 83, 42)

    custom = with_prices({"m1": 150, "y1": 900})            # m3 остаётся по умолчанию
    assert [p.stars for p in custom] == [150, 250, 900]
    assert savings_stars(custom[1], custom) == 200 and savings_percent(custom[1], custom) == 44
    assert savings_stars(custom[2], custom) == 900          # год: 12 * 150 - 900
    cheap = with_prices({"m1": 50})                         # месяц дешевле — у трёх месяцев выгоды нет
    assert savings_stars(cheap[1], cheap) < 0


def test_payload_roundtrip_and_validation():
    from premium import DEFAULT_PLANS, make_payload, parse_payload
    plan = DEFAULT_PLANS[1]
    assert parse_payload(make_payload(plan, 42)) == (plan, "42", 250)
    assert parse_payload("premium:m3:42") == (plan, "42", None)          # счета старого формата
    for bad in (None, "", "other:m3:42", "premium:zz:42", "premium:m3:42:abc", "premium:m3:42:0",
                "premium:m3:42:99999", "premium:m3:42:5:6"):
        assert parse_payload(bad) is None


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


# ---------------- рецепты ----------------

RECIPE_JSON = """{"is_recipe": true, "dish": "Плов", "method": "тушение", "ingredients": [
 {"name": "Курица", "grams": 500, "kcal": 800, "protein": 100, "fat": 40, "carbs": 0, "assumed": false},
 {"name": "Рис сухой", "grams": 300, "kcal": 1050, "protein": 21, "fat": 3, "carbs": 231, "assumed": false},
 {"name": "Вода", "grams": 600, "kcal": 0, "protein": 0, "fat": 0, "carbs": 0, "assumed": true}],
 "cooked_grams": 1500, "cooked_given": false, "servings": 4, "confidence": 0.8, "comment": "ок"}"""


def test_recipe_totals_and_per_100g():
    from recipe import eaten, parse_recipe, per_100g, per_100g_raw, per_portion, set_cooked_weight, weight_change_percent
    r = parse_recipe(RECIPE_JSON)
    assert r["is_recipe"] and r["raw_grams"] == 1400 and r["cooked_grams"] == 1500
    assert r["total"]["kcal"] == 1850 and r["cooked_source"] == "estimate"
    assert round(per_100g(r)["kcal"], 2) == 123.33          # 1850 / 1500 * 100
    assert round(per_100g_raw(r)["kcal"], 2) == 132.14      # 1850 / 1400 * 100
    assert round(weight_change_percent(r), 1) == 7.1        # привес: рис впитал воду
    assert round(eaten(r, 250)["kcal"], 1) == 308.3
    p = per_portion(r)
    assert p["kcal"] == 462.5 and p["grams"] == 375

    w = set_cooked_weight(r, 1850)                          # пользователь взвесил готовое
    assert w["cooked_source"] == "user" and round(per_100g(w)["kcal"]) == 100
    assert r["cooked_grams"] == 1500                        # исходный рецепт не изменился


def test_recipe_frying_loss_is_reported():
    from formatting import format_recipe
    from recipe import parse_recipe
    fried = parse_recipe(RECIPE_JSON.replace('"cooked_grams": 1500', '"cooked_grams": 1000'))
    assert "ужарка −29%" in format_recipe(fried)
    assert "привес +7%" in format_recipe(parse_recipe(RECIPE_JSON))
    assert "На 100 г готового" in format_recipe(fried) and "Порция" in format_recipe(fried)


def test_recipe_edge_cases():
    from recipe import parse_recipe
    assert not parse_recipe('{"is_recipe": false, "ingredients": []}')["is_recipe"]
    r = parse_recipe('{"is_recipe": true, "ingredients": [{"name": "a", "grams": 200, "kcal": 100}]}')
    assert r["cooked_grams"] == 200 and r["servings"] is None   # нет оценки веса — вес не меняется
    with pytest.raises(ValueError):
        parse_recipe("нет json")


def test_looks_like_recipe():
    from recipe import looks_like_recipe
    assert looks_like_recipe("курица 500 г, рис 300 г, масло 40 г")
    assert looks_like_recipe("мука 200г\nсахар 50 гр\nмолоко 250 мл\n2 шт яйца")
    assert not looks_like_recipe("борщ 300 г")
    assert not looks_like_recipe("2 яйца и тост с маслом")
    assert not looks_like_recipe("я съел 200 грамм риса")


def test_recipe_prompt_and_escalation_flags():
    from types import SimpleNamespace as NS
    from ai import AIClient

    cfg = make_cfg(escalation_model="claude-sonnet-5-5")
    calls = []

    async def fake_create(**kw):
        calls.append(kw)
        low = RECIPE_JSON.replace('"confidence": 0.8', '"confidence": 0.2')
        return NS(stop_reason="end_turn", content=[NS(type="text", text=low)], usage=NS(input_tokens=10, output_tokens=10))

    ai = AIClient(cfg)
    ai.client = NS(messages=NS(create=fake_create))
    r = asyncio.run(ai.analyze_recipe(text="курица 500 г, рис 300 г", allow_escalation=False))
    assert r["is_recipe"] and len(calls) == 1 and "рецепту" in calls[0]["system"]
    asyncio.run(ai.analyze_recipe(text="курица 500 г, рис 300 г", allow_escalation=True))
    assert [c["model"] for c in calls] == ["claude-haiku-5-5"] * 2 + ["claude-sonnet-5-5"]


def test_can_escalate_modes():
    from common import can_escalate

    class FakeDb:
        def __init__(self, premium): self.premium = premium
        async def get_premium_until(self, uid): return "2030-01-01" if self.premium else None

    esc = "claude-sonnet-5-5"
    run = lambda cfg, premium, uid=5: asyncio.run(can_escalate(cfg, FakeDb(premium), uid))
    assert run(make_cfg(escalation_model=esc, escalation_mode="premium"), True)
    assert not run(make_cfg(escalation_model=esc, escalation_mode="premium"), False)
    assert run(make_cfg(escalation_model=esc, escalation_mode="premium", admin_ids=frozenset({5})), False)
    assert run(make_cfg(escalation_model=esc, escalation_mode="all"), False)
    assert not run(make_cfg(escalation_model=esc, escalation_mode="off"), True)
    assert not run(make_cfg(escalation_model="", escalation_mode="all"), True)


@pytest.mark.skipif(not TEST_DSN, reason="нужен TEST_DATABASE_URL")
def test_db_add_entry():
    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        async with db.pool.acquire() as c:
            await c.execute("TRUNCATE entries")
        await db.add_entry(7, "2026-02-02", "Плов (250 г)", 250, 308.3, 25, 10, 40)
        rows = await db.day_entries(7, "2026-02-02")
        assert len(rows) == 1 and rows[0]["dish"] == "Плов (250 г)" and round(rows[0]["kcal"], 1) == 308.3
        await db.close()

    asyncio.run(run())


@pytest.mark.skipif(not TEST_DSN, reason="нужен TEST_DATABASE_URL")
def test_price_settings():
    from premium import with_prices

    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        await db.reset_prices()
        assert await db.get_prices() == {}
        await db.set_price("m1", 120)
        await db.set_price("m1", 130)            # перезапись
        await db.set_price("y1", 600)
        assert await db.get_prices() == {"m1": 130, "y1": 600}
        assert [p.stars for p in with_prices(await db.get_prices())] == [130, 250, 600]
        await db.reset_prices()
        assert await db.get_prices() == {}
        await db.close()

    asyncio.run(run())


def test_verify_init_data():
    import hashlib, hmac, json, time
    from urllib.parse import urlencode
    from web import verify_init_data

    def sign(uid, age=0, token="123:abc"):
        d = {"auth_date": str(int(time.time()) - age), "user": json.dumps({"id": uid})}
        chk = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
        sec = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        d["hash"] = hmac.new(sec, chk.encode(), hashlib.sha256).hexdigest()
        return urlencode(d)

    assert verify_init_data(sign(5), "123:abc") == {"id": 5}
    assert verify_init_data(sign(5, token="9:x"), "123:abc") is None
    assert verify_init_data(sign(5, age=100000), "123:abc") is None
    assert verify_init_data(sign(5).replace("%22id%22%3A+5", "%22id%22%3A+6"), "123:abc") is None
    assert verify_init_data("", "123:abc") is None


@pytest.mark.skipif(not TEST_DSN, reason="нужен TEST_DATABASE_URL")
def test_gifts_and_usernames():
    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        await db.pool.execute("DELETE FROM gifts WHERE code = 'tcode'")
        await db.pool.execute("DELETE FROM gift_redemptions WHERE code = 'tcode'")
        await db.pool.execute("UPDATE users SET username = NULL WHERE username = 'test_user'")
        await db.create_gift("tcode", 10, 2, 1)
        s, until, days = await db.redeem_gift("tcode", 9001)
        assert s == "ok" and days == 10 and until is not None
        assert (await db.redeem_gift("tcode", 9001))[0] == "already"
        assert (await db.redeem_gift("tcode", 9002))[0] == "ok"
        assert (await db.redeem_gift("tcode", 9003))[0] == "used_up"
        assert (await db.redeem_gift("nope", 9003))[0] == "not_found"
        assert await db.delete_gift("tcode") and not await db.delete_gift("tcode")
        await db.remember_username(9001, "Test_User")
        assert await db.find_user_by_username("@test_user") == 9001
        assert await db.find_user_by_username("nobody_here") is None
        await db.close()

    asyncio.run(run())


def test_parse_gift_args():
    from payments import parse_gift_args
    assert parse_gift_args("30") == (30, 1) and parse_gift_args("7 50") == (7, 50)
    for bad in ("", "0", "abc", "30 0", "30 5000", "4000", "1 2 3", "30 x"):
        assert parse_gift_args(bad) is None


@pytest.mark.skipif(not TEST_DSN, reason="нужен TEST_DATABASE_URL")
def test_referrals():
    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        await db.pool.execute("DELETE FROM usage WHERE user_id BETWEEN 801 AND 804")
        await db.pool.execute("DELETE FROM users WHERE user_id BETWEEN 801 AND 804")
        for u in (801, 802, 803, 804):
            await db.ensure_user(u)
        assert not await db.attach_referral(801, 801)            # сам себя
        assert not await db.attach_referral(802, 999999)         # пригласивший не существует
        assert await db.attach_referral(802, 801)
        assert not await db.attach_referral(802, 803)            # уже привязан
        await db.add_usage(804, "2026-01-01")
        assert not await db.attach_referral(804, 801)            # уже пользовался ботом
        assert await db.get_premium_until(801) is None
        assert await db.claim_referral_reward(802, 3, 30) == 801   # первый разбор друга
        assert await db.get_premium_until(801) is not None
        assert await db.claim_referral_reward(802, 3, 30) is None  # повторно не начисляется
        assert await db.claim_referral_reward(803, 3, 30) is None  # не приглашённый
        assert await db.ref_stats(801) == (1, 1)
        await db.close()

    asyncio.run(run())


@pytest.mark.skipif(not TEST_DSN, reason="нужен TEST_DATABASE_URL")
def test_revoke_premium():
    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        await db.pool.execute("DELETE FROM users WHERE user_id = 811")
        await db.grant_premium(811, 10)
        until = await db.revoke_premium(811, 4)
        assert until is not None and await db.get_premium_until(811) is not None
        assert await db.revoke_premium(811, 30) is None          # убавили больше, чем было
        assert await db.get_premium_until(811) is None
        await db.grant_premium(811, 5)
        assert await db.revoke_premium(811) is None and await db.get_premium_until(811) is None
        await db.close()

    asyncio.run(run())


def test_list_users():
    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        await db.pool.execute("DELETE FROM users WHERE user_id = 990001")
        await db.remember_username(990001, "UsersTestAnna")
        rows = await db.list_users("@userstestanna")
        assert [r["user_id"] for r in rows] == [990001]
        assert (await db.list_users("990001"))[0]["username"] == "userstestanna"
        assert await db.list_users("nonexistent_zzz") == []
        await db.pool.execute("DELETE FROM users WHERE user_id = 990001")
        await db.close()
    asyncio.run(run())


class FakeBot:
    def __init__(self):
        self.sent, self.refunded = [], []

    async def me(self):
        return type("Me", (), {"username": "TestBot"})()

    async def send_message(self, uid, text, **kw):
        self.sent.append((uid, text))

    async def refund_star_payment(self, user_id, telegram_payment_charge_id):
        self.refunded.append((user_id, telegram_payment_charge_id))


def test_admin_api():
    import web

    async def run():
        db = Database(TEST_DSN)
        await db.connect()
        uid = 990100
        for t in ("users", "payments"):
            await db.pool.execute(f"DELETE FROM {t} WHERE user_id = $1", uid)
        await db.pool.execute("DELETE FROM campaigns WHERE tag = 'tt1'")
        for k in ("price:m1", "text:intro", "ref:friend", "ref:inviter", "ref:max"):
            await db.delete_setting(k)
        bot = FakeBot()
        c = web.Ctx(cfg=type("C", (), {"timezone": "UTC", "premium_daily_limit": 50, "daily_limit": 5,
                                       "escalation_mode": "off", "escalation_model": ""})(),
                    db=db, bot=bot, admin_id=1)
        # люди
        await db.remember_username(uid, "TestAnna", "Анна Тест")
        r = await web.a_users(c, {"q": "анна"})
        assert any(u["id"] == uid for u in r["users"])
        # premium
        g = await web.a_grant(c, {"id": uid, "days": 10})
        assert g["until"] and g["notified"] and bot.sent[0][0] == uid
        r = await web.a_revoke(c, {"id": uid, "days": 4})
        assert r["until"]
        await web.a_revoke(c, {"id": uid})
        try:
            await web.a_revoke(c, {"id": uid})
            assert False
        except web.ApiError:
            pass
        try:
            await web.a_grant(c, {"id": uid, "days": 0})
            assert False
        except web.ApiError:
            pass
        # цены
        p = await web.a_price_set(c, {"plan": "m1", "stars": 77})
        assert p["plans"][0]["stars"] == 77
        p = await web.a_prices_reset(c, {})
        assert p["plans"][0]["stars"] == p["plans"][0]["default"]
        # тексты
        t = await web.a_text_set(c, {"part": "intro", "text": "Привет <b>мир</b> <script> & 5 < 6"})
        assert "&lt;script&gt;" in t["intro"] and "<b>мир</b>" in t["intro"] and t["custom"]["intro"]
        t = await web.a_texts_reset(c, {})
        assert not t["custom"]["intro"]
        # реклама + подарки + рефералы
        a = await web.a_ad_create(c, {"tag": "TT-1!", "bonus": 2})
        assert [x["tag"] for x in a["ads"]][0] == "tt1" and a["ads"][0]["link"].endswith("start=ad_tt1")
        assert await db.set_source(uid, "tt1") and not await db.set_source(uid, "tt1")
        a = await web.a_ads(c, {})
        assert a["ads"][0]["came"] == 1 and a["ads"][0]["paid"] == 0
        await web.a_ad_delete(c, {"tag": "tt1"})
        gc = await web.a_gift_create(c, {"days": 3, "uses": 2})
        assert "start=gift_" in gc["link"]
        await web.a_gift_delete(c, {"code": gc["link"].split("gift_")[1]})
        rf = await web.a_ref_set(c, {"friend": 3, "inviter": 3, "max": 10})
        assert rf["max"] == 10
        # платежи и возврат
        await db.pool.execute("INSERT INTO payments (user_id, plan, days, stars, charge_id) "
                              "VALUES ($1, 'm1', 30, 100, 'tc-990100')", uid)
        assert (await web.a_payments(c, {}))["payments"][0]["charge_id"] == "tc-990100"
        r = await web.a_refund(c, {"charge_id": "tc-990100"})
        assert bot.refunded == [(uid, "tc-990100")]
        for t in ("users",):
            await db.pool.execute(f"DELETE FROM {t} WHERE user_id = $1", uid)
        await db.close()
    asyncio.run(run())


def test_admin_token():
    from adminauth import make_admin_token, verify_admin_token
    t = make_admin_token(42, "tok", now=1000)
    assert verify_admin_token(t, "tok", now=1500) == 42
    assert verify_admin_token(t, "other", now=1500) is None
    assert verify_admin_token(t.replace("42.", "43."), "tok", now=1500) is None
    assert verify_admin_token(t, "tok", now=1000 + 8 * 24 * 3600) is None
    assert verify_admin_token("мусор", "tok") is None


def test_nutrition():
    from nutrition import parse_number, targets
    t = targets("m", 30, 80, 180)          # Миффлин: 10*80+6.25*180-5*30+5 = 1780
    assert t["bmr"] == 1780 and t["keep"] == 2450
    assert t["lose"] < t["keep"] < t["gain"]
    assert targets("f", 30, 60, 165)["bmr"] == 1320          # 600+1031.25-150-161=1320.25
    assert targets("f", 80, 35, 150)["lose"] >= 1200          # нижняя граница
    assert parse_number("72,5 кг", 30, 300) == 72.5 and parse_number("abc", 1, 2) is None
    assert parse_number("500", 30, 300) is None
