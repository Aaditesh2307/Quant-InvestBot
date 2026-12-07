import math

import pytest

from investbot.analysis import metrics, owner_earnings, valuation
from investbot.analysis.valuation import dcf_value, reverse_dcf


def test_book_value_formula_matches_brief_and_adjusts_minority(company):
    a = company.annuals[0]
    ps = metrics.balance_sheet_per_share(a)
    assert ps["bvps_raw_formula"] == pytest.approx((a.total_assets - a.total_liabilities) / a.shares_outstanding)
    assert ps["bvps"] == pytest.approx(a.common_equity / a.shares_outstanding)  # minority removed
    assert ps["ncav_per_share"] == pytest.approx((a.current_assets - a.total_liabilities) / a.shares_outstanding)


def test_dcf_reduces_to_gordon_growth_when_growth_constant():
    oe0, r, g = 100.0, 0.12, 0.05
    v = dcf_value(oe0, r, g, g, high_years=5, fade_years=5)["value"]
    assert v == pytest.approx(oe0 * (1 + g) / (r - g), rel=1e-9)


def test_dcf_rejects_r_below_terminal_growth():
    with pytest.raises(ValueError):
        dcf_value(100, 0.05, 0.05, 0.06)


def test_reverse_dcf_inverts_dcf():
    price = dcf_value(50.0, 0.12, 0.09, 0.05)["value"]
    assert reverse_dcf(price, 50.0, 0.12, 0.05) == pytest.approx(0.09, abs=1e-6)
    assert reverse_dcf(price, -1.0, 0.12, 0.05) is None


def test_owner_earnings_greenwald_maintenance_capex(company):
    oe = owner_earnings.compute(company, 3)
    row = oe["rows"][0]
    cur, prev = company.annuals[0], company.annuals[1]
    growth_capex = oe["ppe_to_sales"] * (cur.revenue - prev.revenue)
    expected_maint = min(cur.capex, max(cur.capex - growth_capex, cur.depreciation))
    assert row["maintenance_capex"] == pytest.approx(expected_maint)
    assert row["owner_earnings"] == pytest.approx(
        cur.net_income + cur.depreciation + cur.change_in_working_capital - expected_maint)
    # oldest year has no prior revenue: maintenance = D&A (capped at capex), flagged as an estimate
    old = company.annuals[-1]
    assert oe["rows"][-1]["maintenance_capex"] == pytest.approx(min(old.capex, old.depreciation))
    assert "maintenance capex (no prior year)" in oe["rows"][-1]["imputed"]
    assert oe["all_positive"]


def test_growth_profile_recovers_10pct_cagr(company):
    g = metrics.growth_profile(metrics.history(company))
    assert g["revenue_cagr"] == pytest.approx(0.10, abs=1e-9)
    assert g["eps_cagr"] == pytest.approx(0.10, abs=1e-9)
    assert g["sustainable_growth"] == pytest.approx(g["roe_avg"] * 0.6, rel=0.05)


def test_scenarios_are_ordered(company, settings):
    oe = owner_earnings.compute(company, 3)
    g = metrics.growth_profile(metrics.history(company))
    val = valuation.owner_earnings_scenarios(oe, company.annuals[0].shares_outstanding, g, settings["valuation"])
    c = val["cases"]
    assert c["bear"]["value"] < c["base"]["value"] < c["bull"]["value"]
    assert val["base_growth"] == pytest.approx(0.10, abs=1e-9)


def test_negative_owner_earnings_disables_dcf(company, settings):
    for a in company.annuals:
        a.net_income = -abs(a.net_income)
    oe = owner_earnings.compute(company, 3)
    g = metrics.growth_profile(metrics.history(company))
    val = valuation.owner_earnings_scenarios(oe, 100e6, g, settings["valuation"])
    assert not val["available"]


def test_one_off_gains_excluded_from_owner_earnings(company):
    base = owner_earnings.compute(company, 3)["rows"][0]["owner_earnings"]
    company.annuals[0].unusual_items = 50e7
    company.annuals[0].net_income += 50e7
    oe = owner_earnings.compute(company, 3)
    assert oe["rows"][0]["owner_earnings"] == pytest.approx(base)
    assert oe["warnings"]


def test_graham_number():
    x = valuation.cross_checks(eps=10, bvps=100, norm_oe_ps=12, r=0.12)
    assert x["graham_number"] == pytest.approx(math.sqrt(22.5 * 10 * 100))
    assert x["earnings_power_value"] == pytest.approx(100)
