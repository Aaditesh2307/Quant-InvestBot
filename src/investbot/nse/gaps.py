"""Which reporting periods are missing, overall and per company.

Expected periods are derived from the calendar, never hard-coded: every quarter end (Mar/Jun/Sep/Dec) from the
earliest period loaded up to the latest quarter whose results are due by today (SEBI LODR: 45 days after a
quarter, 60 days after the March year-end). A company counts as having a period if any filing for it was listed
(consolidated or standalone, parsed or still pending)."""
from __future__ import annotations

import calendar
import sqlite3
from collections import defaultdict
from datetime import date, timedelta

DUE_DAYS = {3: 60, 6: 45, 9: 45, 12: 45}
KIND = {3: "Q4 / annual (P&L + balance sheet + cash flow)", 6: "Q1 (P&L only)",
        9: "Q2 / half-year (P&L + balance sheet + cash flow)", 12: "Q3 (P&L only)"}


def quarter_ends(start: date, end: date) -> list[date]:
    out, y, m = [], start.year, ((start.month - 1) // 3 + 1) * 3
    while True:
        d = date(y, m, calendar.monthrange(y, m)[1])
        if d > end:
            return out
        if d >= start:
            out.append(d)
        m += 3
        if m > 12:
            y, m = y + 1, 3


def expected(first: date, today: date) -> list[date]:
    return [d for d in quarter_ends(first, today) if d + timedelta(days=DUE_DAYS[d.month]) <= today]


def analyse(conn: sqlite3.Connection, today: date | None = None, min_companies: int = 100) -> dict:
    today = today or date.today()
    rows = conn.execute("SELECT company_name, symbol, period_ended, status FROM nse_filings").fetchall()
    by_period = defaultdict(set)
    have = defaultdict(set)
    parsed = defaultdict(set)
    sym = {}
    for name, s, pe, st in rows:
        try:
            d = date.fromisoformat(pe)
        except (TypeError, ValueError):
            continue
        by_period[d].add(name)
        have[name].add(d)
        if st == "ok":
            parsed[d].add(name)
        if s:
            sym[name] = s
    # the first period with broad coverage starts the timeline (a handful of very late old filings do not)
    main = sorted(d for d, v in by_period.items() if len(v) >= min_companies)
    first = main[0] if main else min(by_period, default=today)
    exp = expected(first, today)
    periods = [dict(period=d, kind=KIND[d.month], companies=len(by_period.get(d, ())), parsed=len(parsed.get(d, ())),
                    due=d + timedelta(days=DUE_DAYS[d.month])) for d in exp]
    missing_everywhere = [p for p in periods if p["companies"] < min_companies]
    loaded = [p["period"] for p in periods if p["companies"] >= min_companies]
    companies = []
    for name, ds in have.items():
        span = [d for d in loaded if d >= min(ds)]           # nothing expected before a company's first filing
        miss = [d for d in span if d not in ds]
        last = max(ds)
        companies.append(dict(company=name, symbol=sym.get(name, ""), first=min(ds), last=last,
                              present=len([d for d in span if d in ds]), expected=len(span), missing=miss,
                              holes=[d for d in miss if d < last],            # skipped a quarter, then filed again
                              stopped=bool(loaded) and last < loaded[-1],     # delisted / merged / not yet filed
                              starts_late=bool(loaded) and min(ds) > loaded[0]))
    companies.sort(key=lambda c: (-len(c["missing"]), c["company"]))
    return dict(today=today, first=first, periods=periods, missing_everywhere=missing_everywhere, loaded=loaded,
                companies=companies)
