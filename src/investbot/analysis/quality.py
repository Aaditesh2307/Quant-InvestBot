"""Data-quality gate, Buffett business-quality checklist and Piotroski F-score."""
from __future__ import annotations

from datetime import datetime, timezone

from ..models import CompanyFundamentals, PriceQuote
from .util import div


def _issue(level, code, msg):
    return {"level": level, "code": code, "message": msg}


def data_quality(f: CompanyFundamentals, price: PriceQuote, settings: dict, now: datetime) -> list[dict]:
    d = settings["data"]
    issues = []
    a = f.annuals
    if len(a) < d["min_years"]:
        if a and len(a) >= d.get("provisional_min_years", d["min_years"]):
            issues.append(_issue("warning", "provisional_history",
                                 f"Only {len(a)} annual statement(s): PROVISIONAL rating on no-growth value; "
                                 f"{d['min_years']}+ years needed for the full growth model"))
        elif not a:
            issues.append(_issue("error", "no_annual", "No full-year results in the loaded filings (only quarterly). "
                                 "Import the annual / 4th-quarter filings (menu option 9 explains which)"))
        else:
            issues.append(_issue("error", "too_few_years", f"Only {len(a)} annual statements (need {d['min_years']})"))
    elif len(a) < 5:
        issues.append(_issue("warning", "short_history", f"Only {len(a)} years of history; 5+ preferred"))
    if not a:
        return issues
    latest = a[0]
    now_utc = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    age = (now_utc.date() - latest.period_end).days
    if age > d["max_statement_age_days"]:
        issues.append(_issue("error", "stale_statements", f"Latest annual statement is {age} days old ({latest.period_end})"))
    as_of = price.as_of if price.as_of.tzinfo else price.as_of.replace(tzinfo=timezone.utc)
    p_age = (now_utc - as_of).days
    if p_age > d["max_price_age_days"]:
        issues.append(_issue("error", "stale_price", f"Price is {p_age} days old ({price.as_of:%Y-%m-%d})"))
    if price.price <= 0:
        issues.append(_issue("error", "bad_price", "Non-positive price"))
    if price.currency and f.currency and price.currency.upper() != f.currency.upper():
        issues.append(_issue("error", "currency_mismatch", f"Price in {price.currency} but statements in {f.currency}"))
    critical = ["net_income", "common_equity", "shares_outstanding", "total_assets", "total_liabilities"]
    missing = [k for k in critical if getattr(latest, k) is None]
    if missing:
        issues.append(_issue("error", "missing_fields", f"Latest year missing: {', '.join(missing)}"))
    if not f.sector_known:
        issues.append(_issue("error", "unknown_sector",
                             "Sector unknown: cannot tell whether to use the industrial or the bank/NBFC model. "
                             "Set sector or company_type in the data."))
    if not f.is_financial:
        gaps = []
        for y in a[:settings["valuation"]["normalize_years"] + 1]:  # every year the valuation actually uses
            soft = [k for k in ("revenue", "operating_cash_flow", "capex", "depreciation", "change_in_working_capital",
                                "total_debt", "interest_expense") if getattr(y, k) is None]
            if soft:
                gaps.append(f"FY{y.period_end.year}: {', '.join(soft)}")
        if gaps:
            issues.append(_issue("warning", "missing_soft_fields", "Missing fields — " + "; ".join(gaps)))
        if latest.total_assets and latest.total_liabilities is not None and f.company_type is None:
            lev = latest.total_liabilities / latest.total_assets
            if lev > 0.85:
                issues.append(_issue("warning", "lender_shaped",
                                     f"Liabilities are {lev:.0%} of assets, typical of a bank/NBFC. If it is one, "
                                     "set company_type='financial'; the owner-earnings model does not fit lenders."))
    if (latest.common_equity or 0) <= 0 and latest.common_equity is not None:
        issues.append(_issue("error", "negative_equity", "Common equity is negative; book-based measures invalid"))
    for y in a:
        if None not in (y.total_assets, y.total_liabilities, y.common_equity):
            rhs = y.total_liabilities + y.common_equity + (y.minority_interest or 0) + (y.preferred_equity or 0)
            gap = abs(y.total_assets - rhs) / y.total_assets if y.total_assets else 0
            if gap > d["balance_tolerance"]:
                issues.append(_issue("warning", "balance_mismatch",
                                     f"{y.period_end}: assets differ from liabilities+equity by {gap:.1%}"))
    current = f.shares_outstanding_latest or price.shares_outstanding
    if current and latest.shares_outstanding:
        r = current / latest.shares_outstanding
        if abs(r - 1) > 0.50:
            # Per-share values would be compared with a price on a different share basis (verified: Vesuvius
            # FY2024 filing 2.03 cr shares vs 20.3 cr today after a 10:1 split -> every per-share number 10x off).
            issues.append(_issue("error", "share_basis_mismatch",
                                 f"Shares today ({current / 1e7:,.2f} cr) vs latest statements "
                                 f"({latest.shares_outstanding / 1e7:,.2f} cr): {r:.2f}x. A split/bonus/merger since "
                                 "the filing puts price and per-share values on different bases"))
        elif abs(r - 1) > 0.10:
            issues.append(_issue("warning", "share_count_changed",
                                 f"Current share count differs from last balance sheet by {r - 1:+.0%} "
                                 "(issue/buyback?). Per-share values use the balance-sheet count; verify."))
    if f.reported_bvps and latest.common_equity and latest.shares_outstanding:
        ours = latest.common_equity / latest.shares_outstanding
        diff = abs(ours - f.reported_bvps) / f.reported_bvps
        if diff > 0.15:
            issues.append(_issue("error" if diff > 0.30 else "warning", "provider_inconsistency",
                                 f"Provider's own book value/share ({f.reported_bvps:,.2f}) differs from statement-derived "
                                 f"({ours:,.2f}) by {diff:.0%}: possible standalone/consolidated mix or data error. "
                                 "Reconcile with the annual report (use --fundamentals manual) before acting."))
    for i in range(len(a) - 1):
        s0, s1 = a[i].shares_outstanding, a[i + 1].shares_outstanding
        if s0 and s1 and abs(s0 / s1 - 1) > 0.15:
            issues.append(_issue("warning", "share_jump",
                                 f"Share count changed {s0 / s1 - 1:+.0%} in FY{a[i].period_end.year} (merger/QIP/bonus/buyback): "
                                 "per-share history and growth rates are not like-for-like"))
        gap = (a[i].period_end - a[i + 1].period_end).days
        if gap < 330 or gap > 400:
            issues.append(_issue("warning", "irregular_period", f"Gap of {gap} days between {a[i+1].period_end} and {a[i].period_end}"))
    if f.is_financial:
        issues.append(_issue("warning", "financial_sector",
                             "Financial company: using justified P/B model; owner-earnings/debt checks do not apply"))
    return issues


def _check(name, value, passed, rule, critical=False):
    """passed: True / False / None (None = not enough data to judge; excluded from the score)."""
    return {"name": name, "value": value, "passed": passed, "rule": rule, "critical": critical and passed is False}


def _ge(x, threshold):
    return None if x is None else x >= threshold


def _le(x, threshold):
    return None if x is None else x <= threshold


def skipped(reason: str) -> dict:
    return {"checks": [], "passed": 0, "evaluated": 0, "total": 0, "score": None, "coverage": None,
            "critical_failures": [], "skipped": reason}


def buffett_checklist(hist: list[dict], growth: dict, oe: dict | None, q: dict, financial: bool
) -> dict:
    latest = hist[0] if hist else {}
    ni = [h["net_income"] for h in hist]
    # A CAGR is undefined when EPS is <= 0. That is a loss, not missing data: fail if the latest year is a loss;
    # only a loss-to-profit turnaround (oldest <= 0, latest > 0) is genuinely not judgeable.
    eps_new = latest.get("eps")
    eps_growth_ok = (False if eps_new is not None and eps_new <= 0
                     else _ge(growth.get("eps_cagr"), q["min_growth"]))
    checks = [
        _check("ROE (avg)", growth.get("roe_avg"), _ge(growth.get("roe_avg"), q["min_roe"]), f">= {q['min_roe']:.0%}"),
        _check("ROE (worst year)", growth.get("roe_min"), _ge(growth.get("roe_min"), q["min_roe"] * 0.8),
               f">= {q['min_roe'] * 0.8:.0%}: consistently high, not one good year"),
        _check("Net income positive every year", None,
               None if (not ni or None in ni) else all(x > 0 for x in ni), "no loss years", critical=True),
        _check("EPS growth (CAGR)", growth.get("eps_cagr"), eps_growth_ok,
               f">= {q['min_growth']:.0%}: beats inflation"),
        _check("Revenue growth (CAGR)", growth.get("revenue_cagr"), _ge(growth.get("revenue_cagr"), q["min_growth"]),
               f">= {q['min_growth']:.0%}: beats inflation"),
        _check("Share dilution (CAGR)", growth.get("share_count_cagr"),
               _le(growth.get("share_count_cagr"), q["max_dilution_cagr"]), f"<= {q['max_dilution_cagr']:.0%}/yr"),
    ]
    if not financial:
        de = latest.get("debt_to_equity")
        ic = latest.get("interest_coverage")
        ic_pass = True if latest.get("no_interest") else _ge(ic, q["min_interest_coverage"])
        oe_pos = oe["all_positive"] if oe else None
        checks += [
            _check("ROCE (avg)", growth.get("roce_avg"), _ge(growth.get("roce_avg"), q["min_roce"]), f">= {q['min_roce']:.0%}"),
            _check("Debt / equity", de, _le(de, q["max_debt_to_equity"]), f"<= {q['max_debt_to_equity']}",
                   critical=de is not None and de > 2 * q["max_debt_to_equity"] + 0.5),
            _check("Interest coverage", ic, ic_pass, f">= {q['min_interest_coverage']}x (or reported zero interest)"),
            _check("FCF conversion (avg)", growth.get("fcf_conversion_avg"),
                   _ge(growth.get("fcf_conversion_avg"), q["min_fcf_conversion"]), f">= {q['min_fcf_conversion']:.0%} of net income"),
            _check("Operating-margin stability (CV)", growth.get("operating_margin_cv"),
                   _le(growth.get("operating_margin_cv"), q["max_margin_cv"]), f"<= {q['max_margin_cv']}: durable pricing power"),
            _check("Owner earnings positive every year", None, oe_pos, "all years > 0",
                   critical=bool(oe) and oe["normalized"] is not None and oe["normalized"] <= 0),
            # Stability (CV) cannot see a steady decline (Accelya: CV 0.11 passes while margins fell 31-33% -> 15-27%)
            _check("Operating-margin direction", growth.get("operating_margin_slope"),
                   None if growth.get("operating_margin_slope") is None else growth["operating_margin_slope"] >= -0.01,
                   "not falling more than 1 pp a year (trend of annual margins)"),
        ]
    from .metrics import dividend_health
    dh = dividend_health(hist)
    if dh["pays"]:
        checks.append(_check("Dividend sustainable", None, dh["ok"],
                             "not paid beyond profit while cash or equity shrink"
                             + (f" (found: {'; '.join(dh['flags'])})" if dh["flags"] else "")))
    judged = [c for c in checks if c["passed"] is not None]
    passed = sum(1 for c in judged if c["passed"])
    return {"checks": checks, "passed": passed, "evaluated": len(judged), "total": len(checks),
            "score": passed / len(judged) if judged else None,
            "coverage": len(judged) / len(checks) if checks else 0.0,
            "not_assessed": [c["name"] for c in checks if c["passed"] is None],
            "critical_failures": [c["name"] for c in checks if c["critical"]]}


def _gt(a, b):
    return None if a is None or b is None else a > b


def piotroski(hist: list[dict], f: CompanyFundamentals) -> dict | None:
    if len(f.annuals) < 2:
        return None
    c, p = f.annuals[0], f.annuals[1]
    hc, hp = hist[0], hist[1]
    lev_c, lev_p = div(c.total_debt, c.total_assets), div(p.total_debt, p.total_assets)
    gm_c = hc["gross_margin"] if hc["gross_margin"] is not None else hc["operating_margin"]
    gm_p = hp["gross_margin"] if hp["gross_margin"] is not None else hp["operating_margin"]
    tests = {
        "Positive net income": _gt(c.net_income, 0),
        "Positive operating cash flow": _gt(c.operating_cash_flow, 0),
        "ROA improved": _gt(hc["roa"], hp["roa"]),
        "Cash flow > net income (accrual quality)": _gt(c.operating_cash_flow, c.net_income),
        "Leverage fell": None if lev_c is None or lev_p is None else lev_c <= lev_p,
        "Current ratio improved": _gt(hc["current_ratio"], hp["current_ratio"]),
        "No share dilution": (None if not c.shares_outstanding or not p.shares_outstanding
                              else c.shares_outstanding <= p.shares_outstanding * 1.005),
        "Margin improved": _gt(gm_c, gm_p),
        "Asset turnover improved": _gt(hc["asset_turnover"], hp["asset_turnover"]),
    }
    return {"score": sum(1 for v in tests.values() if v), "evaluated": sum(1 for v in tests.values() if v is not None),
            "tests": tests}
