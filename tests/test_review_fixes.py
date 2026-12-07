"""Regression tests for the 7-Dec-2026 review findings (each test names the real case it comes from)."""
from collections import defaultdict
from datetime import date

import pytest

from investbot.analysis.screen import screen
from investbot.analysis.trends import build, needs_review
from investbot.nse.series import Series, unit_errors

CR = 1e7
Q = {"Q3-24": ("2024-10-01", "2024-12-31"), "Q3-23": ("2023-10-01", "2023-12-31"),
     "Q2-24": ("2024-07-01", "2024-09-30"), "Q1-24": ("2024-04-01", "2024-06-30"), "H1-24": ("2024-04-01", "2024-09-30")}


def series(durations: dict, instants: dict | None = None, fmt="INDAS") -> Series:
    dur, inst = defaultdict(list), defaultdict(list)
    for k, facts in durations.items():
        s, e = Q.get(k, k)
        for el, v in facts.items():
            dur[(el, s, e)].append(("2025-01-01", v * CR))
    for e, facts in (instants or {}).items():
        for el, v in facts.items():
            inst[(el, e)].append(("2025-01-01", v * CR))
    return Series("TEST", "Test Ltd", fmt, False, {"u": {"period_ended": "2024-12-31", "disseminated": "x"}}, dur, inst)


def pnl(rev, pbt, fin=0.0, oi=0.0, ni=None):
    return {"RevenueFromOperations": rev, "ProfitBeforeExceptionalItemsAndTax": pbt, "FinanceCosts": fin,
            "OtherIncome": oi, "ProfitBeforeTax": pbt, "ProfitLossForPeriod": pbt * 0.75 if ni is None else ni}


def test_lender_margin_is_pretax_not_ebit():
    # PFC Q3 FY25: revenue 26,000, finance cost 16,000, PBT 9,000 -> EBIT margin ~96%, pre-tax margin ~35%
    t = build(series({"Q3-24": pnl(26000, 9000, fin=16000), "Q3-23": pnl(23000, 7500, fin=14500)}))
    assert t.lender
    assert any(x.startswith("Pre-tax margin 34.6%") for _, x in t.signals)


def test_small_base_is_not_a_percentage():
    # WEBELSOLAR-like: revenue Rs 147 cr vs Rs 0.5 cr a year ago
    t = build(series({"Q3-24": pnl(147, 30), "Q3-23": pnl(0.5, -2)}))
    assert t.compare["revenue"] is None
    assert any(c == "small-base" for c, _ in t.flags)


def test_move_above_500pct_needs_review_and_is_not_scored():
    # IWEL-like: core profit +596% YoY on a meaningful base
    t = build(series({"Q3-24": pnl(500, 139), "Q3-23": pnl(450, 20)}))
    assert needs_review(t) and t.compare["profit"] is None
    assert not any(sc != 0 and "Core profit" in x for sc, x in t.signals)


def test_negative_revenue_company_is_excluded():
    # VLSFINANCE Q3 FY25: revenue -Rs 57.8 cr (mark-to-market loss on investments)
    t = build(series({"Q3-24": pnl(-57.8, -70), "Q3-23": pnl(40, 30)}))
    assert t.verdict == "EXCLUDED" and "negative" in t.excluded


def test_old_balance_sheet_is_ignored():
    # IL&FS Transportation: latest balance sheet from 2019 next to 2024 quarterly P&L
    bs = lambda a, l: {"Assets": a, "Liabilities": l, "Equity": a - l}
    t = build(series({"Q3-24": pnl(100, 10), "Q3-23": pnl(90, 8)}, {"2019-03-31": bs(100, 900), "2018-03-31": bs(200, 800)}))
    assert any(c == "stale-bs" for c, _ in t.flags)
    assert not any("Negative equity" in x for _, x in t.signals)


def test_acquisition_flagged_when_assets_jump():
    bs = lambda a, l: {"Assets": a, "Liabilities": l, "Equity": a - l}
    t = build(series({"Q3-24": pnl(300, 30), "Q3-23": pnl(100, 10)}, {"2024-09-30": bs(2000, 900), "2024-03-31": bs(1000, 400)}))
    assert any(c == "acquisition" for c, _ in t.flags) and needs_review(t)


def test_half_year_inconsistent_with_its_quarters_is_flagged():
    # PATELENG H1 FY25: owners' profit Rs 1.6 cr in the half-year filing, quarters Rs 48 + Rs 81 cr
    d = {"Q1-24": pnl(1000, 80, ni=48), "Q2-24": pnl(1100, 110, ni=81), "H1-24": pnl(2100, 190, ni=1.6),
         "Q3-24": pnl(1200, 139, ni=80), "Q3-23": pnl(1000, 45, ni=70)}
    t = build(series(d))
    assert any(c == "inconsistent" for c, _ in t.flags)


def _rows(caps: dict, revs: dict):
    rows, chosen = [], {}
    for u, (pe, cap) in caps.items():
        chosen[u] = {"period_ended": pe, "disseminated": pe}
        rows.append(dict(xbrl_url=u, element="PaidUpValueOfEquityShareCapital", value=cap, instant=True,
                         start_date=None, end_date=pe))
        y, m = int(pe[:4]), int(pe[5:7])
        start = f"{y if m > 3 else y - 1}-{m - 2:02d}-01" if m > 3 else f"{y}-01-01"
        rows.append(dict(xbrl_url=u, element="RevenueFromOperations", value=revs[u], instant=False,
                         start_date=start, end_date=pe))
    return rows, chosen


def test_unit_error_found_from_capital_and_revenue():
    # PFC Dec-2023: capital and revenue exactly 100x too small (lakhs declared, crores entered)
    caps = {"a": ("2023-06-30", 3300e7), "b": ("2023-09-30", 3300e7), "c": ("2023-12-31", 33e7), "d": ("2024-03-31", 3300e7)}
    revs = {"a": 22000e7, "b": 23000e7, "c": 240e7, "d": 24000e7}
    assert unit_errors(*_rows(caps, revs)) == {"c": -2}


def test_no_unit_error_on_a_real_capital_change():
    caps = {"a": ("2023-06-30", 10e7), "b": ("2023-09-30", 10e7), "c": ("2023-12-31", 15e7), "d": ("2024-03-31", 15e7)}
    revs = {"a": 100e7, "b": 110e7, "c": 120e7, "d": 125e7}
    assert unit_errors(*_rows(caps, revs)) == {}


def _act(**kw):
    base = {"close": 100.0, "last_date": date(2026, 12, 4), "series": "EQ", "days_traded": 20, "trading_days": 20,
            "adtv": 5e7}
    return {"TEST": {**base, **kw}, "__window__": {"files": 20, "newest": date(2026, 12, 4)}}


def _sr_with_shares(shares_cr: float):
    d = {"Q3-24": {**pnl(500, 60), "PaidUpValueOfEquityShareCapital": shares_cr * 10, "FaceValueOfEquityShareCapital": 1e-6},
         "Q3-23": pnl(450, 50)}
    return series(d)


def test_untraded_company_is_not_ranked():
    sr = _sr_with_shares(10)
    t = build(sr)
    assert screen(t, sr, {"__window__": {"files": 20, "newest": date(2026, 12, 4)}}, today=date(2026, 12, 7)).status == "NOT TRADED"


def test_small_illiquid_company_is_not_ranked():
    sr = _sr_with_shares(1)        # 1 cr shares x Rs 100 = Rs 100 cr market cap
    t = build(sr)
    sc = screen(t, sr, _act(adtv=0.2e7), today=date(2026, 12, 7))
    assert sc.status == "SMALL / ILLIQUID" and sc.mcap == pytest.approx(100 * CR)


def test_liquid_company_passes_and_is_marked_stale():
    sr = _sr_with_shares(100)      # Rs 10,000 cr
    t = build(sr)
    sc = screen(t, sr, _act(), today=date(2026, 12, 7))
    assert sc.status == "OK" and sc.stale


def test_shrinking_balance_sheet_is_not_scored_as_improving():
    # Accelya review: "Assets -19% grew faster than liabilities -37%" was a +1
    bs = lambda a, l: {"Assets": a, "Liabilities": l, "Equity": a - l}
    t = build(series({"Q3-24": pnl(100, 10), "Q3-23": pnl(100, 10)}, {"2024-09-30": bs(810, 315), "2024-03-31": bs(1000, 500)}))
    assert not any(sc > 0 and "Assets" in x for sc, x in t.signals)
    assert any("shrank" in x for _, x in t.signals)


def test_base_growth_is_low_when_eps_shrinks():
    from investbot.analysis.valuation import base_growth
    from investbot.config import load_settings
    v = load_settings()["valuation"]
    g, notes = base_growth({"revenue_cagr": 0.043, "eps_cagr": -0.09, "years": 3}, v, tier="quality")
    assert g == pytest.approx(0.02)          # Accelya: was 6% (quality floor)
    g2, _ = base_growth({"revenue_cagr": 0.12, "eps_cagr": 0.08, "years": 4}, v)
    assert g2 == pytest.approx(0.08)         # lower of the two


def test_dividend_paid_from_balance_sheet_is_flagged():
    from investbot.analysis.metrics import dividend_health
    hist = [dict(net_income=95, dividends=127, payout_ratio=127 / 95, cash=76, equity=250, dps=35),
            dict(net_income=129, dividends=110, payout_ratio=110 / 129, cash=120, equity=270, dps=40),
            dict(net_income=94, dividends=90, payout_ratio=90 / 94, cash=169, equity=288, dps=40)]
    d = dividend_health(hist)
    assert d["ok"] is False and any("cut" in f for f in d["flags"])


def test_backtest_summary_ranks_quintiles_and_chooses_weights_out_of_sample():
    import random
    from investbot.analysis import backtest as bt
    random.seed(1)
    rows = []
    for d in ["2024-03-15", "2024-06-14", "2024-09-13", "2024-12-14", "2025-03-16"]:
        for i in range(200):
            score = random.uniform(-5, 5)
            r = {"formed": d, "symbol": f"S{i}", "verdict": "IMPROVING" if score > 3 else "MIXED", "score": score,
                 "status": "OK", "fscore": random.randint(0, 9), "fscore_n": 9, "latest": d, "mcap_cr": 1000 + i}
            for k in bt.VARIANTS:
                r[f"score:{k}"] = score if k == "current" else random.uniform(-5, 5)
            for h in bt.HORIZONS:
                r[h] = 0.01 * score + random.gauss(0, 0.02)       # higher score -> higher return
            rows.append(r)
    s = bt.summarise(rows)
    q = s["by"]["6M"]["quintiles"]
    assert q[4][0] > q[0][0]                                     # top quintile beats bottom
    assert s["weights"]["chosen_on_train"] == "current" and not s["weights"]["adopt"]
    assert set(s["train"]).isdisjoint(s["test"])
