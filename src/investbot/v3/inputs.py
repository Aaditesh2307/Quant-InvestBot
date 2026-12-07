"""Value-driver inputs from validated filings (Principle 4): NOPAT, invested capital, ROIC, ROE, reinvestment.

  EBIT            = pre-tax profit before exceptional items + finance costs - other income
                    (other income mostly comes from cash, which is added to the value separately)
  NOPAT           = trailing-12-month EBIT x (1 - tax rate); the company's own 3-year average tax rate, 25% fallback
  invested capital = equity (incl. minority) + debt - cash and liquid investments
  ROIC            = NOPAT / average invested capital, averaged over up to 5 years
  reinvestment    = (capex - depreciation + working-capital build-up) / NOPAT: what the company actually puts back"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import date

from ..nse.series import days


@dataclass
class Inputs:
    revenue_ttm: float | None = None
    ebit_ttm: float | None = None
    ni_ttm: float | None = None            # owners' share
    ttm_end: str | None = None
    ttm_note: str = ""
    tax_rate: float = 0.25
    tax_note: str = "25% fallback"
    nopat: float | None = None
    nopat_note: str = ""
    roic: float | None = None
    roic_years: list = field(default_factory=list)
    roe: float | None = None               # owners' profit / average owners' equity, averaged
    roe_years: list = field(default_factory=list)
    equity: float | None = None            # owners' equity, latest usable balance sheet
    equity_total: float | None = None      # incl. minority
    minority: float = 0.0
    debt: float = 0.0
    cash: float = 0.0
    bs_date: str | None = None
    shares: float | None = None            # diluted where filed, else basic
    reinvestment_rate: float | None = None
    payout: float | None = None
    revenues: list = field(default_factory=list)       # (fy end, revenue), newest first
    op_margins: list = field(default_factory=list)     # annual EBIT margins, newest first
    notes: list = field(default_factory=list)


def _ttm(trend) -> dict | None:
    """Sum of the latest four consecutive quarters (direct or derived)."""
    qs, seen = [], set()
    for p in trend.periods:
        if p.kind == "Q" and p.end not in seen:
            seen.add(p.end)
            qs.append(p)
    qs.sort(key=lambda p: p.end, reverse=True)
    if len(qs) < 4 or (date.fromisoformat(qs[0].end) - date.fromisoformat(qs[3].end)).days > 300:
        return None
    four = qs[:4]
    tot = lambda k: sum(getattr(p, k) for p in four) if all(getattr(p, k) is not None for p in four) else None
    return {"end": four[0].end, "revenue": tot("revenue"), "ebit": tot("op_profit"), "ni": tot("net_income"),
            "labels": [p.label for p in four]}


def build(sr, f, trend, dq, lender: bool) -> Inputs:
    """sr: Series; f: CompanyFundamentals (annuals newest first); trend: trends.Trend; dq: checks.DQ."""
    x = Inputs()
    ann = [a for a in f.annuals if a.period_end.isoformat() not in dq.bad_balance_sheets or a.revenue is not None]
    if dq.history_break:      # do not join pre- and post-merger numbers
        cut = [a for a in ann if a.period_end.isoformat() >= dq.history_break]
        if len(cut) < len(ann):
            x.notes.append(f"History starts at {dq.history_break} (merger-sized change in total assets); "
                           f"{len(ann) - len(cut)} earlier year(s) not used")
            ann = cut or ann[:1]
    x.revenues = [(a.period_end.isoformat(), a.revenue) for a in ann if a.revenue is not None]
    x.op_margins = [a.operating_income / a.revenue for a in ann if a.operating_income is not None and a.revenue and a.revenue > 0]
    # tax: own 3-year average effective rate
    rates = [a.tax_provision / a.pretax_income for a in ann[:3]
             if a.tax_provision is not None and a.pretax_income and a.pretax_income > 0]
    rates = [r for r in rates if 0 <= r <= 0.5]
    if rates:
        x.tax_rate, x.tax_note = statistics.mean(rates), f"3-year average effective rate ({len(rates)} year(s))"
    # trailing twelve months
    t = _ttm(trend)
    if t:
        x.revenue_ttm, x.ebit_ttm, x.ni_ttm, x.ttm_end = t["revenue"], t["ebit"], t["ni"], t["end"]
        x.ttm_note = "trailing 12 months: " + ", ".join(reversed(t["labels"]))
    elif ann:
        a = ann[0]
        x.revenue_ttm, x.ebit_ttm, x.ni_ttm, x.ttm_end = a.revenue, a.operating_income, a.net_income, a.period_end.isoformat()
        x.ttm_note = f"latest full year to {a.period_end} (four consecutive quarters not available)"
    if x.ebit_ttm is not None:
        x.nopat = x.ebit_ttm * (1 - x.tax_rate)
        x.nopat_note = f"EBIT Rs {x.ebit_ttm / 1e7:,.0f} cr x (1 - {x.tax_rate:.0%} tax)"
    # latest usable balance sheet
    snaps = [d for d in sr.instants() if d not in dq.bad_balance_sheets]
    if snaps:
        st = sr.stock(snaps[0])
        x.bs_date = snaps[0]
        eq_parent, eq_total = st.get("common_equity_parent"), st.get("total_equity")
        if sr.fmt == "BANKING":
            cap, res = st.get("capital"), st.get("reserves")
            eq_parent = cap + res if cap is not None and res is not None else None
            eq_total = eq_parent
        x.minority = st.get("minority_interest") or 0.0
        x.equity = eq_parent if eq_parent else (eq_total - x.minority if eq_total is not None else None)
        x.equity_total = eq_total if eq_total is not None else (x.equity + x.minority if x.equity is not None else None)
        x.debt = st.get("total_debt") or 0.0
        x.cash = st.get("cash_and_investments") or 0.0
    a0 = f.annuals[0] if f.annuals else None
    x.shares = (a0.diluted_shares or a0.shares_outstanding) if a0 else None
    # ROIC and ROE by year (average of opening and closing capital)
    for i, a in enumerate(ann[:5]):
        prev = ann[i + 1] if i + 1 < len(ann) else None
        ic = lambda y: ((y.common_equity or 0) + (y.minority_interest or 0) + (y.total_debt or 0) - (y.cash_and_investments or 0)) \
            if y and y.common_equity is not None else None
        ics = [v for v in (ic(a), ic(prev)) if v is not None]
        if not lender and a.operating_income is not None and ics:
            avg_ic = statistics.mean(ics)
            nopat_y = a.operating_income * (1 - x.tax_rate)
            if avg_ic > 0:
                x.roic_years.append((a.period_end.isoformat(), nopat_y / avg_ic))
        eqs = [y.common_equity for y in (a, prev) if y and y.common_equity]
        if a.net_income is not None and eqs and statistics.mean(eqs) > 0:
            x.roe_years.append((a.period_end.isoformat(), a.net_income / statistics.mean(eqs)))
    if x.roic_years:
        x.roic = statistics.mean(v for _, v in x.roic_years)
    if x.roe_years:
        x.roe = statistics.mean(v for _, v in x.roe_years)
    # what the company actually reinvests, and pays out
    rr, po = [], []
    for a in ann[:3]:
        if a.operating_income and a.operating_income > 0 and a.capex is not None and a.depreciation is not None:
            nop = a.operating_income * (1 - x.tax_rate)
            wc = -(a.change_in_working_capital or 0.0)        # cash-flow sign: negative = cash absorbed = invested
            rr.append((a.capex - a.depreciation + wc) / nop)
        if a.dividends_paid is not None and a.net_income and a.net_income > 0:
            po.append(a.dividends_paid / a.net_income)
    if rr:
        x.reinvestment_rate = statistics.mean(rr)
    if po:
        x.payout = statistics.mean(po)
    return x
