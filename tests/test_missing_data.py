"""Regression tests for the missing-data / no-data bugs (one test per bug)."""
import sqlite3

import pytest
from conftest import NOW, make_company, quote

from investbot import cli
from investbot.analysis import analyze, owner_earnings
from investbot.providers.base import ProviderError


def checks_by_name(r):
    return {c["name"]: c for c in r["quality"]["checks"]}


# 1. crash: base value <= 0 (bank earning below its growth rate)
def test_value_destroying_bank_does_not_crash(settings):
    c = make_company(sector="Financial Services", industry="Banks - Regional")
    for a in c.annuals:
        a.net_income *= 0.05            # ROE ~1.3%, below the ~2.9% growth the model assumes
    r = analyze(c, quote(100), settings, NOW)
    assert r["valuation"]["available"] is False and r["valuation"]["value_destroying"]
    assert r["decision"]["signal"] in ("AVOID", "NO SIGNAL")


# 2 + 3. missing data is neither a pass nor a fail
def test_missing_debt_is_not_treated_as_debt_free(company, settings):
    for a in company.annuals:
        a.total_debt = None
    ch = checks_by_name(analyze(company, quote(500), settings, NOW))
    assert ch["Debt / equity"]["passed"] is None
    assert ch["ROCE (avg)"]["passed"] is None


def test_missing_interest_is_na_but_reported_zero_passes(company, settings):
    company.annuals[0].interest_expense = None
    assert checks_by_name(analyze(company, quote(500), settings, NOW))["Interest coverage"]["passed"] is None
    company.annuals[0].interest_expense = 0.0
    assert checks_by_name(analyze(company, quote(500), settings, NOW))["Interest coverage"]["passed"] is True


def test_not_assessed_checks_are_excluded_from_score(company, settings):
    base = analyze(company, quote(500), settings, NOW)["quality"]
    for a in company.annuals:
        a.operating_income = None       # kills the two margin checks (stability, direction)
    q = analyze(company, quote(500), settings, NOW)["quality"]
    assert q["evaluated"] == base["evaluated"] - 2 and q["score"] == pytest.approx(1.0)


def test_too_few_judgeable_checks_gives_no_signal(company, settings):
    for a in company.annuals:
        a.total_debt = a.operating_income = a.ebit = a.revenue = a.operating_cash_flow = None
    d = analyze(company, quote(500), settings, NOW)["decision"]
    assert d["signal"] == "NO SIGNAL" and "quality checks could be judged" in d["reasons"][0]


# 4. silent imputation
def test_year_without_capex_and_da_is_not_estimated(company):
    company.annuals[1].capex = None
    company.annuals[1].depreciation = None
    oe = owner_earnings.compute(company, 3)
    assert oe["rows"][1]["owner_earnings"] is None          # was NI + dWC (overstated) before
    assert oe["all_positive"] is None
    assert oe["normalized"] is not None                      # 2 real years remain in the window


def test_imputed_inputs_cap_confidence_and_are_named(company, settings):
    fv = analyze(company, quote(1), settings, NOW)["decision"]["levels"]["fair_value"]
    company.annuals[0].capex = None          # capex feeds the valuation base (maintenance capex): estimated -> low
    d = analyze(company, quote(fv), settings, NOW)["decision"]
    assert d["confidence"] == "low"
    assert any("estimated inputs" in x and "capex" in x for x in d["reasons"])


def test_missing_working_capital_does_not_lower_confidence(company, settings):
    """v2: the valuation base excludes working-capital swings, so a missing WC line is irrelevant to value."""
    base = analyze(company, quote(100), settings, NOW)
    company.annuals[0].change_in_working_capital = None
    r = analyze(company, quote(100), settings, NOW)
    assert r["decision"]["levels"]["fair_value"] == base["decision"]["levels"]["fair_value"]


def test_gaps_in_older_years_are_warned(company, settings):
    company.annuals[2].capex = None
    dq = analyze(company, quote(500), settings, NOW)["data_quality"]
    assert any(i["code"] == "missing_soft_fields" and "FY2024: capex" in i["message"] for i in dq)


# 6. single gate: errors stop later stages
def test_blocking_error_skips_valuation_and_quality(company, settings):
    r = analyze(company, quote(500, days_old=30), settings, NOW)
    assert r["quality"]["skipped"] and r["owner_earnings"] is None and not r["valuation"]["available"]
    assert r["history"]                                      # facts still shown


# 8. sector detection
def test_unknown_sector_blocks_signal(settings):
    c = make_company(sector=None, industry=None)
    assert analyze(c, quote(500), settings, NOW)["decision"]["signal"] == "NO SIGNAL"
    c.company_type = "non_financial"
    assert analyze(c, quote(500), settings, NOW)["decision"]["signal"] != "NO SIGNAL"


def test_lender_shaped_balance_sheet_warns(company, settings):
    for a in company.annuals:
        a.total_liabilities = a.total_assets * 0.9
    dq = analyze(company, quote(500), settings, NOW)["data_quality"]
    assert any(i["code"] == "lender_shaped" for i in dq)


# 5 + 7. every symbol recorded; analysis crash isolated; stale-cache fallback
def _run(tmp_path, *symbols):
    return cli.main(["analyze", *symbols, "--fundamentals", "manual", "--price-source", "manual",
                     "--db", str(tmp_path / "t.db"), "--out", str(tmp_path / "out")])


def test_missing_symbol_is_recorded_not_dropped(tmp_path):
    assert _run(tmp_path, "EXAMPLE", "NOSUCHCO") == 0
    rows = sqlite3.connect(tmp_path / "t.db").execute("SELECT symbol, signal FROM runs ORDER BY symbol").fetchall()
    assert rows == [("EXAMPLE", "BUY"), ("NOSUCHCO", "NO SIGNAL")]
    summary = next((tmp_path / "out").rglob("SUMMARY.md")).read_text()
    assert "NOSUCHCO" in summary


def test_analysis_crash_does_not_abort_run(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise ZeroDivisionError("simulated")
    monkeypatch.setattr(cli, "analyze", boom)
    assert _run(tmp_path, "EXAMPLE") == 1                  # all failed -> non-zero exit
    row = sqlite3.connect(tmp_path / "t.db").execute("SELECT signal, payload FROM runs").fetchone()
    assert row[0] == "NO SIGNAL" and "simulated" in row[1]


def test_stale_cache_used_when_refetch_fails(tmp_path, monkeypatch):
    assert _run(tmp_path, "EXAMPLE") == 0                   # populates cache
    from investbot.providers.manual_provider import ManualProvider

    def fail(self, symbol, exchange="NSE"):
        raise ProviderError("network down")
    monkeypatch.setattr(ManualProvider, "get_fundamentals", fail)
    assert cli.main(["analyze", "EXAMPLE", "--refresh", "--fundamentals", "manual", "--price-source", "manual",
                     "--db", str(tmp_path / "t.db"), "--out", str(tmp_path / "out")]) == 0
    payload = sqlite3.connect(tmp_path / "t.db").execute(
        "SELECT payload FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "using cached statements" in payload


def test_loss_making_eps_fails_growth_check_not_na(company, settings):
    company.annuals[0].net_income = -abs(company.annuals[0].net_income)
    assert checks_by_name(analyze(company, quote(500), settings, NOW))["EPS growth (CAGR)"]["passed"] is False


def test_split_after_filing_blocks_signal(company, settings):
    q = quote(50)
    q.shares_outstanding = company.annuals[0].shares_outstanding * 10   # 10:1 split since the filing
    r = analyze(company, q, settings, NOW)
    assert r["decision"]["signal"] == "NO SIGNAL"
    assert any(i["code"] == "share_basis_mismatch" for i in r["data_quality"])
