import pytest
import json

from conftest import NOW, make_company, quote

from investbot.analysis import analyze


def fair(company, settings):
    return analyze(company, quote(1000), settings, NOW)["decision"]["levels"]["fair_value"]


def test_buy_when_cheap_and_quality_passes(company, settings):
    fv = fair(company, settings)
    lv = analyze(company, quote(1000), settings, NOW)
    bear = lv["decision"]["levels"]["bear_value"]
    cons = lv["valuation"]["conservative"]["value"]
    r = analyze(company, quote(min(bear, cons) * 0.9), settings, NOW)   # cheap even on pessimistic inputs
    assert r["decision"]["signal"] == "BUY", r["decision"]["reasons"]
    assert r["decision"]["status"] == "UNDERVALUED"
    assert r["decision"]["levels"]["buy_below"] == fv * (1 - settings["signal"]["margin_of_safety"])


def test_buy_capped_at_hold_when_only_cheap_on_base_case(company, settings):
    # Accelya review: BUY at 50% of base value, but above the bear-case and conservative-growth values -> HOLD
    fv = fair(company, settings)
    r = analyze(company, quote(fv * 0.5), settings, NOW)
    assert r["decision"]["signal"] == "HOLD" and r["decision"]["reasons"][0].startswith("Capped at HOLD")


def test_hold_near_fair_value(company, settings):
    r = analyze(company, quote(fair(company, settings)), settings, NOW)
    assert r["decision"]["signal"] == "HOLD"
    assert r["decision"]["status"] == "FAIRLY VALUED"


def test_sound_business_far_above_bull_case_is_hold_expensive_not_sell(company, settings):
    r = analyze(company, quote(fair(company, settings) * 5), settings, NOW)
    assert r["decision"]["signal"] == "HOLD" and r["decision"]["expensive"]
    assert r["decision"]["status"] == "OVERVALUED"


def test_sell_when_far_above_bull_case_and_trend_deteriorating(company, settings):
    trend = {"verdict": "DETERIORATING", "as_of": "Qtr Oct-Dec 2024"}
    r = analyze(company, quote(fair(company, settings) * 5), settings, NOW, trend=trend)
    assert r["decision"]["signal"] == "SELL" and "weakening" in r["decision"]["reasons"][0]


def test_quality_company_gets_lower_discount_rate_and_terminal_floor(company, settings):
    r = analyze(company, quote(10), settings, NOW)
    assert r["risk"]["tier"] in ("quality", "default", "risky")
    if r["risk"]["tier"] == "quality":
        assert r["valuation"]["cases"]["base"]["r"] == settings["valuation"]["risk_tiers"]["quality_rate"]
        assert r["valuation"]["base_growth"] >= settings["valuation"]["terminal_growth"]


def test_stale_price_gives_no_signal(company, settings):
    r = analyze(company, quote(10, days_old=30), settings, NOW)
    assert r["decision"]["signal"] == "NO SIGNAL"
    assert any("Price is" in x for x in r["decision"]["reasons"])


def test_short_history_gives_provisional_rating_on_no_growth_value(settings):
    r = analyze(make_company(years=1), quote(10), settings, NOW)
    d = r["decision"]
    assert d["signal"] != "NO SIGNAL" and d["confidence"] == "provisional" and d.get("provisional")
    assert r["valuation"]["method"] == "earnings_power_provisional"
    base = r["valuation"]["cases"]["base"]
    assert base["value"] == pytest.approx(base["oe0"] / settings["valuation"]["discount_rate"])
    assert "PROVISIONAL" in d["reasons"][0]


def test_no_history_gives_no_signal(settings):
    c = make_company(years=1)
    c.annuals = []
    assert analyze(c, quote(10), settings, NOW)["decision"]["signal"] == "NO SIGNAL"


def test_cheap_but_low_quality_is_avoid(settings):
    c = make_company()
    for a in c.annuals:           # heavy debt, poor returns, weak conversion
        a.total_debt = a.common_equity * 3
        a.net_income *= 0.3
        a.operating_cash_flow = a.net_income * 0.2
        a.interest_expense = a.ebit / 1.5
    r = analyze(c, quote(1), settings, NOW)
    assert r["decision"]["signal"] == "AVOID", (r["decision"], r["quality"]["score"])


def test_bank_uses_justified_pb(settings):
    c = make_company(sector="Financial Services", industry="Banks - Regional")
    r = analyze(c, quote(100), settings, NOW)
    assert r["valuation"]["method"] == "justified_pb"
    assert r["owner_earnings"] is None
    assert r["decision"]["confidence"] in ("low", "n/a")


def test_analysis_is_deterministic_and_serializable(company, settings):
    a = analyze(company, quote(500), settings, NOW)
    b = analyze(company, quote(500), settings, NOW)
    assert json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


def test_vendor_self_contradiction_blocks_signal(company, settings):
    a = company.annuals[0]
    company.reported_bvps = a.common_equity / a.shares_outstanding * 0.6  # vendor disagrees with itself by 40%+
    r = analyze(company, quote(1), settings, NOW)
    assert r["decision"]["signal"] == "NO SIGNAL"


def test_provisional_never_sells_on_price_alone(settings):
    r = analyze(make_company(years=1), quote(1e6), settings, NOW)
    assert r["decision"]["signal"] == "HOLD" and r["decision"]["status"] == "OVERVALUED"


def test_provisional_can_buy_when_cheap_even_at_zero_growth(settings):
    c = make_company(years=1)
    base = analyze(c, quote(1), settings, NOW)["decision"]["levels"]["fair_value"]
    r = analyze(c, quote(base * 0.5), settings, NOW)
    assert r["decision"]["signal"] == "BUY" and r["decision"]["provisional"]
