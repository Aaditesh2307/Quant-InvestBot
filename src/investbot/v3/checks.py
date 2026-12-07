"""Principle 1: validate the data with accounting identities that hold for every company.

Every v2 data error was found by eye on one company: stale filings, lakh/crore mix-ups, renamed companies, Coal
India's restated year. Each breaks an identity that holds for ALL companies, so the checks below catch the same
error on companies nobody has looked at. Failures lower a 0-100 data-quality score that sets confidence
(80+ high, 60-79 medium, below 60 low) and are written to the dq_failures log table.

The point-in-time store these checks read already exists (nse/series.py): every filing is kept as filed, the
newest filing for a period wins ("latest view"), and series.load(as_of=) gives the "as-of view" for backtests.

Limitation found while building this: NSE's Integrated Filing XBRL carries only the current period, not the
prior-year comparative column. A restated comparative (Coal India: Jul-Sep 2025 revenue Rs 30,187 cr as first
filed, Rs 36,553 cr restated) therefore never reaches the store. The restatement still shows up as quarters that
no longer add up to the restated year (Coal India FY26: Rs 1,68,400 cr vs Rs 1,47,443 cr for its four quarters),
so comparisons against the old-basis quarters are flagged and not scored instead of being shown as growth."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..nse.series import Series, days

# check -> (weight in score points at full recency, what happens on failure)
CHECKS = {
    "quarters_sum":   (12, "comparisons against the year's old-basis quarters are flagged, not scored"),
    "bs_balances":    (15, "that balance sheet is not used for valuation"),
    "eps_profit":     (4,  "share count or units flagged"),
    "declared_unit":  (2,  "falls back to the unit-consistency check"),
    "unit_sanity":    (20, "probable unit error: the period is held back from scoring"),
    "restatement":    (2,  "restated values used; frequent restatements lower confidence"),
    "derived_quarter": (5, "the directly filed quarter is preferred"),
    "freshness":      (0,  "stale: not rated"),
    "signs_ranges":   (12, "the period is excluded"),
    "continuity":     (12, "history is broken at the event: earlier years are not joined to later ones"),
}
FIELDS = {"revenue": "revenue", "pre-tax profit": "pretax_income", "net profit": "net_income_total"}
ANNUAL = (350, 380)
QUARTER = (85, 95)


@dataclass
class Failure:
    check: str
    period: str            # ISO end date of the period (or balance-sheet date) that failed
    detail: str

    @property
    def action(self) -> str:
        return CHECKS[self.check][1]


@dataclass
class DQ:
    score: float = 100.0
    confidence: str = "high"
    failures: list[Failure] = field(default_factory=list)
    stale: bool = False
    not_listed: bool = False
    restated_years: dict = field(default_factory=dict)    # FY end -> restated year / sum of its filed quarters
    restated_spans: dict = field(default_factory=dict)    # (FY start, FY end) -> same ratio
    bad_balance_sheets: set = field(default_factory=set)
    excluded_periods: set = field(default_factory=set)    # (start, end)
    unit_suspect: set = field(default_factory=set)        # (start, end) or instant dates
    history_break: str | None = None                      # balance-sheet date of a merger-sized jump

    def summary(self) -> list[str]:
        return [f"{f.check.replace('_', ' ')} ({f.period}): {f.detail}" for f in self.failures]


def _recency(end: str, latest: str) -> float:
    gap = (date.fromisoformat(latest) - date.fromisoformat(end)).days
    return 1.0 if gap <= 456 else 0.5 if gap <= 822 else 0.25


def _durs(sr: Series):
    return sr.durations()


def _chain(pieces: dict, start: str, end: str) -> list | None:
    """Fewest contiguous pieces (s, e) covering start..end (each next piece starts the day after the last ends)."""
    nxt = {}
    for (s, e) in pieces:
        nxt.setdefault(s, []).append(e)
    best = {start: []}
    frontier = [start]
    while frontier:
        new = []
        for s in frontier:
            for e in nxt.get(s, []):
                if e > end:
                    continue
                n = (date.fromisoformat(e) + timedelta(days=1)).isoformat()
                path = best[s] + [(s, e)]
                if e == end:
                    return path
                if n not in best:
                    best[n] = path
                    new.append(n)
        frontier = new
    return None


def quarters_sum(sr: Series, dq: DQ, flows: dict) -> None:
    for (s0, e0), d in flows.items():
        if not ANNUAL[0] <= days(s0, e0) <= ANNUAL[1]:
            continue
        rev_fy = d.get("revenue")
        for label, key in FIELDS.items():
            fy = d.get(key)
            if fy is None:
                continue
            pieces = {(s, e): x.get(key) for (s, e), x in flows.items()
                      if (s, e) != (s0, e0) and s0 <= s and e <= e0 and x.get(key) is not None and days(s, e) < ANNUAL[0]}
            ch = _chain(pieces, s0, e0)
            if not ch or len(ch) < 2:
                continue
            tot = sum(pieces[p] for p in ch)
            scale = max(abs(fy), 0.05 * abs(rev_fy or 0.0))
            if scale and abs(fy - tot) > 0.02 * scale and abs(fy - tot) > 1e6:
                parts = " + ".join(f"{pieces[p] / 1e7:,.0f}" for p in ch)
                dq.failures.append(Failure("quarters_sum", e0, f"{label} for the year Rs {fy / 1e7:,.0f} cr vs its parts "
                                                               f"{parts} = Rs {tot / 1e7:,.0f} cr ({fy / tot - 1:+.0%})" if tot else ""))
                if key == "revenue" and tot:
                    dq.restated_years[e0] = fy / tot
                    dq.restated_spans[(s0, e0)] = fy / tot
                break         # one failure per year is enough


def bs_balances(sr: Series, dq: DQ, stocks: dict) -> None:
    for end, i in stocks.items():
        a, l, eq = i.get("total_assets"), i.get("total_liabilities"), i.get("total_equity")
        if eq is None and i.get("common_equity_parent") is not None:
            eq = i["common_equity_parent"] + (i.get("minority_interest") or 0.0)
        if not a or l is None or eq is None:
            continue
        if abs(a - (l + eq)) > 0.005 * abs(a):
            dq.failures.append(Failure("bs_balances", end, f"assets Rs {a / 1e7:,.0f} cr vs liabilities + equity "
                                                           f"Rs {(l + eq) / 1e7:,.0f} cr ({(l + eq) / a - 1:+.1%})"))
            dq.bad_balance_sheets.add(end)


def eps_profit(sr: Series, dq: DQ, flows: dict, latest_fy) -> None:
    if not latest_fy:
        return
    d = flows[latest_fy]
    ni = d.get("net_income_parent") if d.get("net_income_parent") is not None else d.get("net_income_total")
    eps, paid, face = d.get("basic_eps"), d.get("paid_up_capital"), d.get("face_value")
    if not (ni and eps and paid and face) or abs(eps) < 0.05 or abs(ni) < 1e7:
        return
    implied = ni / eps
    shares = paid / face
    if abs(implied / shares - 1) > 0.03 and not 0.8 <= implied / shares <= 1.25:
        # within -20%..+25% is a share issue, buyback or weighted-average effect, not a data error
        dq.failures.append(Failure("eps_profit", latest_fy[1], f"profit / EPS = {implied / 1e7:,.2f} cr shares vs "
                                                               f"capital / face value = {shares / 1e7:,.2f} cr"))


def declared_unit(conn: sqlite3.Connection | None, sr: Series, dq: DQ) -> None:
    if conn is None:
        return
    latest = max(sr.filings.values(), key=lambda f: (f["period_ended"], f["disseminated"] or ""))
    got = conn.execute("SELECT text FROM xbrl_facts WHERE xbrl_url=? AND element IN "
                       "('LevelOfRoundingUsedInFinancialStatements','LevelOfRounding') LIMIT 1", (latest["xbrl_url"],)).fetchone()
    if not got or not (got[0] or "").strip():
        dq.failures.append(Failure("declared_unit", latest["period_ended"], "rounding level not declared in the latest filing"))


def unit_sanity(sr: Series, dq: DQ, flows: dict, stocks: dict) -> None:
    """Residual unit errors the repair in series.unit_errors could not prove (it needs share capital to agree)."""
    per_day = {(s, e): d["revenue"] / days(s, e) for (s, e), d in flows.items() if d.get("revenue") and d["revenue"] > 0}
    assets = {end: i["total_assets"] for end, i in stocks.items() if i.get("total_assets") and i["total_assets"] > 0}
    for name, series_ in (("revenue per day", per_day), ("total assets", assets)):
        if len(series_) < 3:
            continue
        vals = sorted(series_.values())
        med = vals[len(vals) // 2]
        for k, v in series_.items():
            if v > 50 * med or v < med / 50:
                end = k[1] if isinstance(k, tuple) else k
                dq.failures.append(Failure("unit_sanity", end, f"{name} {v / med:,.0f}x the company's own median"
                                                               if v > med else f"{name} 1/{med / v:,.0f} of the company's own median"))
                dq.unit_suspect.add(k)


def restatement(sr: Series, dq: DQ, latest_end: str) -> None:
    recent = sorted(x for x in sr.restated if x.split()[-1].lstrip("@").split("..")[-1] >= str(int(latest_end[:4]) - 2))
    if len(recent) >= 3:
        dq.failures.append(Failure("restatement", latest_end, f"{len(recent)} values changed between filings in the last "
                                                              f"two years (latest used), e.g. {recent[0]}"))


def derived_quarter(sr: Series, dq: DQ, flows: dict) -> None:
    for (s, e), d in flows.items():
        if not QUARTER[0] <= days(s, e) <= QUARTER[1] or d.get("revenue") is None or e in dq.restated_years:
            continue          # a restated year already explains the mismatch (counted once, in quarters_sum)
        prev_end = (date.fromisoformat(s) - timedelta(days=1)).isoformat()
        for (s0, e0), y in flows.items():
            if e0 != e or s0 >= s or y.get("revenue") is None:
                continue
            p = flows.get((s0, prev_end))
            if not p or p.get("revenue") is None:
                continue
            derived = y["revenue"] - p["revenue"]
            if abs(derived - d["revenue"]) > 0.01 * max(abs(d["revenue"]), 1e7):
                dq.failures.append(Failure("derived_quarter", e, f"revenue Rs {d['revenue'] / 1e7:,.0f} cr filed vs "
                                                                 f"Rs {derived / 1e7:,.0f} cr from year-to-date figures"))
            break


def freshness(dq: DQ, latest_end: str, today: date) -> None:
    from ..analysis.screen import latest_due_quarter
    due = latest_due_quarter(today - timedelta(days=15))      # window + 15 days of grace
    if date.fromisoformat(latest_end) < due:
        dq.stale = True
        dq.failures.append(Failure("freshness", latest_end, f"latest results are for the period ending {latest_end}; "
                                                            f"results to {due} were due (+15 days) by {today}"))


def signs_ranges(sr: Series, dq: DQ, flows: dict, lender: bool) -> None:
    for (s, e), d in flows.items():
        rev = d.get("revenue")
        bad = None
        if rev is not None and rev < 0:
            bad = f"negative revenue Rs {rev / 1e7:,.1f} cr"
        elif (d.get("paid_up_capital") or 0) < 0 or (d.get("face_value") or 0) < 0:
            bad = "negative share capital or face value"          # 0 = left blank by the filer, not an error
        elif not lender and rev and rev > 5e7:     # below Rs 5 cr of revenue a -100% margin is plausible noise
            pbe, fin, oth = d.get("pbt_before_exceptional"), d.get("interest_expense"), d.get("other_income")
            if pbe is not None:
                op = pbe + (fin or 0.0) - (oth or 0.0)
                if abs(op / rev) > 1.0:
                    bad = f"operating margin {op / rev:+.0%}"
        if bad:
            dq.failures.append(Failure("signs_ranges", e, f"{bad} ({s} to {e})"))
            dq.excluded_periods.add((s, e))


def continuity(sr: Series, dq: DQ, stocks: dict) -> None:
    comp = getattr(sr, "company", None)
    if comp is not None and not comp.listed:
        dq.not_listed = True
        dq.failures.append(Failure("continuity", max(stocks) if stocks else "", "not in NSE's current equity list "
                                                                               "(merged, delisted or suspended)"))
    series_ = sorted((end, i["total_assets"]) for end, i in stocks.items() if i.get("total_assets"))
    for (d0, a0), (d1, a1) in zip(series_, series_[1:]):
        if a0 > 0 and (a1 / a0 > 2.5 or a1 / a0 < 0.4) and d1 not in dq.bad_balance_sheets:
            dq.failures.append(Failure("continuity", d1, f"total assets changed {a1 / a0:.1f}x ({d0} to {d1}): merger, "
                                                         "demerger or acquisition; history before it is not comparable"))
            dq.history_break = d1


def run(sr: Series, lender: bool = False, today: date | None = None, conn: sqlite3.Connection | None = None) -> DQ:
    today = today or date.today()
    dq = DQ()
    flows = {(s, e): sr.flow(s, e) for s, e in _durs(sr)}
    stocks = {end: sr.stock(end) for end in sr.instants()}
    if not flows:
        dq.score, dq.confidence = 0.0, "low"
        return dq
    latest_end = max(e for _, e in flows)
    fys = sorted((p for p in flows if ANNUAL[0] <= days(*p) <= ANNUAL[1]), key=lambda p: p[1], reverse=True)
    quarters_sum(sr, dq, flows)
    bs_balances(sr, dq, stocks)
    eps_profit(sr, dq, flows, fys[0] if fys else None)
    declared_unit(conn, sr, dq)
    unit_sanity(sr, dq, flows, stocks)
    derived_quarter(sr, dq, flows)
    signs_ranges(sr, dq, flows, lender)
    continuity(sr, dq, stocks)
    restatement(sr, dq, latest_end)
    freshness(dq, latest_end, today)
    pts = 0.0
    for f in dq.failures:
        w = CHECKS[f.check][0]
        pts += w * (_recency(f.period, latest_end) if f.period else 1.0)
    dq.score = max(0.0, 100.0 - pts)
    dq.confidence = "high" if dq.score >= 80 else "medium" if dq.score >= 60 else "low"
    return dq


def log(conn: sqlite3.Connection, symbol: str, dq: DQ, run_at: str) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS dq_failures (run_at TEXT, symbol TEXT, period TEXT, check_name TEXT,
                    detail TEXT, score REAL)""")
    conn.execute("DELETE FROM dq_failures WHERE symbol=? AND substr(run_at,1,10)=?", (symbol, run_at[:10]))
    conn.executemany("INSERT INTO dq_failures VALUES (?,?,?,?,?,?)",
                     [(run_at, symbol, f.period, f.check, f.detail, dq.score) for f in dq.failures])


def log_result(conn: sqlite3.Connection, result: dict) -> None:
    """Failure log (Principle 1) from an engine result: one row per failed check per run."""
    v = result.get("v3")
    if not v:
        return
    dq = DQ(score=v["dq"]["score"])
    dq.failures = [Failure(c, p, d) for p, c, d in v["dq"].get("failure_rows") or []]
    log(conn, result["company"]["symbol"], dq, result["run_at"])
    conn.commit()


def restated_spans(sr: Series) -> dict:
    """{(FY start, FY end): restated revenue / sum of its filed parts} for years whose quarters no longer add up
    (used by the trend: a year-ago quarter inside such a year is on the old basis)."""
    dq = DQ()
    quarters_sum(sr, dq, {(s, e): sr.flow(s, e) for s, e in _durs(sr)})
    return dq.restated_spans
