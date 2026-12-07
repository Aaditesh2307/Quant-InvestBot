"""How is the company moving? Built from EVERY ingested NSE filing (quarterly, half-year, annual), not just annuals.

What each filing type contains (verified on real NSE XBRL, Dec-2024 period):
  * 1st/3rd-quarter results: P&L for the quarter and year-to-date only. No balance sheet, no prior-year columns.
  * half-year (2nd quarter) and annual results: P&L + balance sheet + cash flow.
So from ONE results CSV the trend is the latest quarter against the earlier quarters of the same year
(year-to-date minus the quarter). Each additional CSV (another period) adds year-on-year comparisons and
balance-sheet history (assets, liabilities, debt, equity over time)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from ..nse.series import Series, days

ADDITIVE = ("revenue", "other_income", "depreciation", "interest_expense", "pretax_income", "tax_provision",
            "net_income_parent", "net_income_total", "net_income_minority", "pbt_before_exceptional",
            "exceptional", "provisions", "operating_cash_flow")

MOVE = 0.05        # +-5% counts as a real move in revenue / profit / balance-sheet items
MARGIN_MOVE = 0.01  # +-1 percentage point margin change

# Signal weights (v2). Profit and cash matter more than a balance-sheet wiggle (review: equal +-1 weights let a
# small balance-sheet move count as much as a profit collapse). NOT yet fitted by backtest: `investbot backtest`
# reports whether higher scores were followed by better returns; change these only on that evidence.
W = {"revenue": 1.0, "profit": 2.0, "margin": 1.0, "cash": 1.5, "annual_revenue": 0.5, "assets_vs_liab": 1.0,
     "equity": 0.5, "debt": 0.5, "leverage": 1.0, "current_ratio": 0.5, "loss": 1.0, "red_flag": 3.0}
IMPROVING_MIN = 3.0           # score at or above: improving
DETERIORATING_MAX = -3.0      # score at or below (or any red flag): deteriorating
SMALL_BASE_ABS = 1e7          # Rs 1 cr: a year-ago value below this (or below 20% of today's) is a "small base"
SMALL_BASE_REL = 0.20
BIG_MOVE = 5.0                # a change above +-500% is flagged for review and not scored
ACQUISITION_ASSETS = 0.5      # assets +50% between balance-sheet dates: acquisition / merger?
BS_MAX_AGE_DAYS = 200         # balance sheet older than ~2 quarters before the latest P&L period: not used
BS_MAX_GAP_DAYS = 400         # two balance sheets further apart than this are not compared
MIN_REVENUE = 1e7             # latest-quarter revenue below Rs 1 cr (or negative): excluded from scoring
LENDER_INTEREST_SHARE = 0.30  # finance cost above 30% of revenue: treat as a lender


def kind(start: str, end: str) -> str | None:
    n = days(start, end)
    for k, (lo, hi) in {"Q": (80, 100), "H": (170, 190), "9M": (260, 280), "FY": (350, 380)}.items():
        if lo <= n <= hi:
            return k
    return None


@dataclass
class Period:
    start: str
    end: str
    kind: str
    revenue: float | None
    net_income: float | None
    pretax: float | None
    op_profit: float | None          # profit before exceptional items, tax and finance cost, minus other income
    eps: float | None
    derived: bool = False            # quarter computed as year-to-date minus earlier year-to-date
    core: float | None = None        # profit before exceptional items and tax: the recurring business
    exceptional: float | None = None # one-off items before tax (+gain / -loss)
    interest: float | None = None    # finance cost
    ocf: float | None = None         # operating cash flow (half-year and annual filings only)
    ni_total: float | None = None    # group profit incl. minority: the right base for operating cash flow (also group)

    @property
    def margin(self):
        return self.net_income / self.revenue if self.revenue and self.net_income is not None else None

    @property
    def op_margin(self):
        return self.op_profit / self.revenue if self.revenue and self.op_profit is not None else None

    @property
    def label(self):
        """Calendar labels: financial years differ (Mar, Jun, Dec year-ends), so 'Q3' would be ambiguous."""
        s, e = date.fromisoformat(self.start), date.fromisoformat(self.end)
        names = {"Q": f"Qtr {s:%b}–{e:%b %Y}", "H": f"6M to {e:%b %Y}", "9M": f"9M to {e:%b %Y}", "FY": f"Year to {e:%b %Y}"}
        return names[self.kind] + (" (derived)" if self.derived else "")


@dataclass
class Snapshot:
    date: str
    assets: float | None
    liabilities: float | None
    equity: float | None
    debt: float | None
    cash: float | None
    current_assets: float | None
    current_liabilities: float | None

    @property
    def liab_to_assets(self):
        return self.liabilities / self.assets if self.assets and self.liabilities is not None else None

    @property
    def debt_to_equity(self):
        return self.debt / self.equity if self.equity and self.equity > 0 and self.debt is not None else None

    @property
    def current_ratio(self):
        return self.current_assets / self.current_liabilities if self.current_liabilities and self.current_assets is not None else None


@dataclass
class Trend:
    symbol: str
    name: str
    fmt: str
    basis: str
    periods: list[Period]
    snapshots: list[Snapshot]
    verdict: str = "INSUFFICIENT DATA"
    score: int = 0
    signals: list[tuple[int, str]] = field(default_factory=list)   # (+1 good / -1 bad / -2 red flag / 0 info, text)
    latest: Period | None = None
    compare: dict = field(default_factory=dict)
    flags: list[tuple[str, str]] = field(default_factory=list)   # (code, text): see REVIEW_FLAGS
    lender: bool = False
    excluded: str | None = None      # reason the company is not scored at all
    ocf_ratio: float | None = None   # operating cash flow / net profit, latest half-year or year
    unit_fixes: dict = field(default_factory=dict)
    formerly: list[str] = field(default_factory=list)
    restated: dict = field(default_factory=dict)   # (FY start, FY end) -> restated / sum of filed quarters


# Flags that take a company out of the ranked lists until a human has looked (the numbers may not be like-for-like).
REVIEW_FLAGS = {"big-move", "acquisition"}


def _owners(d: dict, consolidated: bool) -> float | None:
    from ..providers.nse_provider import _owners_profit
    return _owners_profit(d, consolidated, date(2000, 1, 1), [])


def _period(sr: Series, start: str, end: str, k: str) -> Period:
    d = sr.flow(start, end)
    op = None
    if d.get("pbt_before_exceptional") is not None and d.get("interest_expense") is not None:
        op = d["pbt_before_exceptional"] + d["interest_expense"] - (d.get("other_income") or 0.0)
    return Period(start, end, k, d.get("revenue"), _owners(d, sr.consolidated), d.get("pretax_income"), op,
                  d.get("diluted_eps") if d.get("diluted_eps") is not None else d.get("basic_eps"),
                  core=_core(d), exceptional=d.get("exceptional"), interest=d.get("interest_expense"),
                  ocf=d.get("operating_cash_flow"), ni_total=d.get("net_income_total"))


def _core(d: dict) -> float | None:
    """Profit before exceptional items and tax. Banks file no such line: pre-tax profit minus exceptional items."""
    if d.get("pbt_before_exceptional") is not None:
        return d["pbt_before_exceptional"]
    if d.get("pretax_income") is not None:
        return d["pretax_income"] - (d.get("exceptional") or 0.0)
    return None


def _derive_quarters(sr: Series, have: dict) -> list[Period]:
    """Quarter = longer year-to-date minus shorter year-to-date with the same start (e.g. FY - 9M = Q4)."""
    out = []
    ytd = [(s, e) for (s, e) in sr.durations() if kind(s, e) in ("H", "9M", "FY")]
    starts = {}
    for s, e in sr.durations():
        starts.setdefault(s, []).append(e)
    for s, e in ytd:
        for e0 in starts.get(s, []):
            if e0 >= e:
                continue
            qs = (date.fromisoformat(e0) + timedelta(days=1)).isoformat()
            if kind(qs, e) != "Q" or (qs, e) in have:
                continue
            big, small = sr.flow(s, e), sr.flow(s, e0)
            d = {k: (big[k] - small[k]) if big.get(k) is not None and small.get(k) is not None else None for k in ADDITIVE}
            op = None
            if d["pbt_before_exceptional"] is not None and d["interest_expense"] is not None:
                op = d["pbt_before_exceptional"] + d["interest_expense"] - (d["other_income"] or 0.0)
            p = Period(qs, e, "Q", d["revenue"], _owners(d, sr.consolidated), d["pretax_income"], op, None, derived=True,
                       core=_core(d), exceptional=d["exceptional"], interest=d["interest_expense"],
                       ni_total=d.get("net_income_total"))
            have[(qs, e)] = p
            out.append(p)
    return out


def _snapshot(sr: Series, end: str) -> Snapshot:
    i = sr.stock(end)
    if sr.fmt == "BANKING":
        eq = i["capital"] + i["reserves"] if i.get("capital") is not None and i.get("reserves") is not None else None
        a = i.get("total_assets")
        return Snapshot(end, a, a - eq - (i.get("minority_interest") or 0) if a is not None and eq is not None else None,
                        eq, i.get("total_debt"), None, None, None)
    eq = i.get("common_equity_parent") or (
        i["total_equity"] - (i.get("minority_interest") or 0.0) if i.get("total_equity") is not None else None)
    liab = i.get("total_liabilities")
    if liab is None and i.get("total_assets") is not None and eq is not None:
        liab = i["total_assets"] - eq - (i.get("minority_interest") or 0.0)
    return Snapshot(end, i.get("total_assets"), liab, eq, i.get("total_debt"), i.get("cash_and_investments"),
                    i.get("current_assets"), i.get("current_liabilities"))


def change(new, old):
    if new is None or old is None or old == 0:
        return None
    return (new - old) / abs(old)


def build(sr: Series) -> Trend:
    have = {}
    for s, e in sr.durations():
        k = kind(s, e)
        if k:
            have[(s, e)] = _period(sr, s, e, k)
    _derive_quarters(sr, have)
    periods = sorted(have.values(), key=lambda p: (p.end, -days(p.start, p.end)), reverse=True)
    snaps = [_snapshot(sr, e) for e in sr.instants()]
    t = Trend(sr.symbol, sr.name, sr.fmt, "consolidated" if sr.consolidated else "standalone", periods, snaps)
    t.unit_fixes = dict(getattr(sr, "unit_fixes", {}) or {})
    comp = getattr(sr, "company", None)
    t.formerly = list(comp.formerly) if comp else []
    from ..v3.checks import restated_spans
    t.restated = restated_spans(sr)
    _judge(t)
    return t


def _same_quarter_last_year(t: Trend, q: Period) -> Period | None:
    e = date.fromisoformat(q.end)
    for p in t.periods:
        if p.kind == "Q" and abs((date.fromisoformat(p.end) - date(e.year - 1, e.month, min(e.day, 28))).days) <= 5:
            return p
    return None


def _earlier_quarters_avg(t: Trend, q: Period) -> tuple[Period | None, int]:
    """Average of the quarters before q in the same financial year: (year-to-date - q) / n."""
    for p in t.periods:
        if p.end == q.end and p.kind in ("H", "9M", "FY") and p.revenue is not None:
            n = round((days(p.start, p.end) - days(q.start, q.end)) / 91)
            if n < 1:
                continue
            avg = lambda a, b: (a - b) / n if a is not None and b is not None else None
            return Period(p.start, q.start, "Q", avg(p.revenue, q.revenue), avg(p.net_income, q.net_income),
                          avg(p.pretax, q.pretax), avg(p.op_profit, q.op_profit), None, derived=True,
                          core=avg(p.core, q.core), exceptional=avg(p.exceptional, q.exceptional),
                          interest=avg(p.interest, q.interest)), n
    return None, 0


def is_lender(t: Trend, q: Period | None) -> bool:
    """Banks, NBFCs, housing-finance companies: interest is their cost of doing business, so adding finance cost
    back (EBIT) gives absurd margins (verified: PFC 98.3%, REC 98.1%, LIC Housing 95.4%; their pre-tax margins
    are ~20-40%). By filing format, or finance cost above 30% of revenue (PFC files some quarters in the
    general Ind AS format)."""
    if t.fmt in ("BANKING", "NBFC"):
        return True
    return bool(q and q.revenue and q.revenue > 0 and q.interest and q.interest > LENDER_INTEREST_SHARE * q.revenue)


def _margin(t: Trend, p: Period) -> float | None:
    if not p.revenue or p.revenue <= 0:
        return None
    if t.lender:
        return p.core / p.revenue if p.core is not None else p.margin
    return p.op_margin if p.op_margin is not None else p.margin


def _flag(t: Trend, code: str, text: str) -> None:
    if not any(c == code and x == text for c, x in t.flags):
        t.flags.append((code, text))


def _small_base(cur: float, base: float) -> bool:
    return abs(base) < SMALL_BASE_ABS or abs(base) < SMALL_BASE_REL * abs(cur)


def _judge(t: Trend) -> None:
    sig = t.signals
    cr = lambda x: f"₹{x / 1e7:,.1f} cr"
    for pe, k in sorted(t.unit_fixes.items()):
        _flag(t, "unit-repaired", f"{pe} filing's amounts were 10^{k:+d} off the company's other filings "
                                  f"(lakhs/crores mix-up); repaired")
    quarters = [p for p in t.periods if p.kind == "Q" and p.revenue is not None]
    if quarters:
        q = quarters[0]
        t.latest = q
        t.lender = is_lender(t, q)
        if q.revenue <= 0:
            t.excluded = (f"Revenue {cr(q.revenue)} in the latest quarter: negative or zero revenue (mark-to-market "
                          "losses of an investment company, or no business). Not scored.")
        elif q.revenue < MIN_REVENUE:
            t.excluded = f"Latest-quarter revenue {cr(q.revenue)} is below ₹{MIN_REVENUE / 1e7:.0f} cr: too small to score."
    if t.excluded:
        t.verdict, t.score = "EXCLUDED", 0.0
        return
    if quarters:
        q = t.latest
        ref, how, short = _same_quarter_last_year(t, q), "the same quarter last year", "YoY"
        if ref is None:
            ref, n = _earlier_quarters_avg(t, q)
            how = f"the average of the previous {n} quarter(s) of the same financial year (sequential; seasonality not removed)"
            short = "earlier qtrs this FY"
        if ref is None:
            prev = [p for p in quarters[1:] if p.end < q.end]
            ref, how, short = (prev[0], "the previous quarter (sequential)", "QoQ") if prev else (None, "", "")
        t.compare = {"against": how, "ref": ref}
        how = short
        restated = next((r for (s0, e0), r in t.restated.items() if ref is not None and s0 <= ref.end <= e0), None)
        if ref is not None and restated is not None:
            _flag(t, "restated", f"The comparison quarter ({ref.label}) lies in a year the company later restated: the year's "
                                 f"revenue was refiled {restated - 1:+.0%} above its four quarters. The restated quarter is not "
                                 "in the XBRL (no comparative columns), so the % change is on the old basis and not scored")
        if ref is not None:
            # Revenue
            rg = change(q.revenue, ref.revenue)
            if restated is not None and rg is not None:
                sig.append((0, f"Revenue {rg:+.0%} vs {how} on the pre-restatement basis (year restated "
                               f"{restated - 1:+.0%}: not scored)"))
                rg = None
            elif ref.revenue is not None and q.revenue is not None and _small_base(q.revenue, ref.revenue):
                _flag(t, "small-base", f"Revenue {cr(q.revenue)} vs {cr(ref.revenue)} ({how}): base too small for a % change")
                sig.append((0, f"Revenue {cr(q.revenue)} vs {cr(ref.revenue)} {how} (small base: % not scored)"))
                rg = None
            elif rg is not None and abs(rg) > BIG_MOVE:
                _flag(t, "big-move", f"Revenue {rg:+.0%} {how}: above ±{BIG_MOVE:.0%}, check the filing before trusting it")
                sig.append((0, f"Revenue {rg:+.0%} vs {how} (above ±{BIG_MOVE:.0%}: flagged for review, not scored)"))
                rg = None
            elif rg is not None:
                sig.append((W["revenue"] if rg > MOVE else -W["revenue"] if rg < -MOVE else 0, f"Revenue {rg:+.0%} vs {how}"))
            # Profit: the recurring business (pre-tax, before one-offs) where filed. Verified need: ANSALAPI Q3 FY25
            # net profit Rs 165 cr on Rs 234 cr revenue at a 3.5% operating margin = one-off gain.
            use_core = q.core is not None and ref.core is not None
            cur, base = (q.core, ref.core) if use_core else (q.net_income, ref.net_income)
            lab = "Core profit (pre-tax, before one-offs)" if use_core else "Net profit"
            pg = change(cur, base)
            # unusual year-ago quarter (one-off high or low base): its margin far from the company's typical margin
            others = [_margin(t, p) for p in quarters if p is not q and p is not ref]
            others = [m for m in others if m is not None]
            mref = _margin(t, ref)
            unusual = None
            if mref is not None and len(others) >= 3:
                typ = sorted(others)[len(others) // 2]
                if abs(mref - typ) > max(0.05, 0.5 * abs(typ)):
                    unusual = "high" if mref > typ else "low"
                    _flag(t, "unusual-base", f"Comparison quarter's margin {mref:.1%} vs typical {typ:.1%}: "
                                             f"{unusual} base, growth {'understated' if unusual == 'high' else 'overstated'}")
            wp = W["profit"] * (0.5 if unusual else 1.0)
            if cur is not None and base is not None:
                if cur < 0 <= base:
                    sig.append((-W["red_flag"], f"{lab} swung to a loss this quarter"))
                elif cur >= 0 > base:
                    sig.append((W["profit"] / 2, f"{lab} back in profit this quarter"))
                elif base > 0 and q.revenue and _small_base(cur, base) and base < 0.02 * abs(ref.revenue or 0) + SMALL_BASE_ABS / 2:
                    _flag(t, "small-base", f"{lab} {cr(cur)} vs {cr(base)} ({how}): base too small for a % change")
                    sig.append((0, f"{lab} {cr(cur)} vs {cr(base)} {how} (small base: % not scored)"))
                    pg = None
                elif pg is not None and base > 0 and abs(pg) > BIG_MOVE:
                    _flag(t, "big-move", f"{lab} {pg:+.0%} {how}: above ±{BIG_MOVE:.0%}, check the filing before trusting it")
                    sig.append((0, f"{lab} {pg:+.0%} vs {how} (above ±{BIG_MOVE:.0%}: flagged for review, not scored)"))
                    pg = None
                elif pg is not None and base > 0 and restated is not None:
                    sig.append((0, f"{lab} {pg:+.0%} vs {how} on the pre-restatement basis (not scored)"))
                    pg = None
                elif pg is not None and base > 0:
                    sig.append((wp if pg > MOVE else -wp if pg < -MOVE else 0, f"{lab} {pg:+.0%} vs {how}"
                                + (f" ({unusual} base)" if unusual else "")))
                elif base < 0 and cur < 0:
                    sig.append((-W["loss"], f"{lab} still loss-making"))
            t.compare.update(revenue=rg, profit=pg)
            if q.exceptional and q.net_income and abs(q.exceptional) > 0.2 * abs(q.net_income):
                sig.append((0, f"One-off items ₹{q.exceptional / 1e7:+,.0f} cr this quarter (excluded from core profit)"))
            m, mr = _margin(t, q), mref
            if m is not None and mr is not None:
                dm = m - mr
                t.compare["margin_change"] = dm
                lab = "Pre-tax margin" if t.lender else ("Operating margin" if q.op_margin is not None else "Net margin")
                sig.append((W["margin"] if dm > MARGIN_MOVE else -W["margin"] if dm < -MARGIN_MOVE else 0,
                            f"{lab} {m:.1%} ({dm * 100:+.1f} pp)"))
        cur = q.core if q.core is not None else q.net_income
        if cur is not None and cur < 0 and not any(sc < 0 and "loss" in x for sc, x in sig):
            sig.append((-W["loss"], "Loss-making in the latest quarter (before one-offs)"))

    annual = [p for p in t.periods if p.kind == "FY" and p.revenue is not None]
    if len(annual) >= 2:
        a0, a1 = annual[0], annual[1]
        g = change(a0.revenue, a1.revenue)
        if a1.revenue is not None and _small_base(a0.revenue, a1.revenue):
            sig.append((0, f"Annual revenue {cr(a0.revenue)} vs {cr(a1.revenue)} (small base: % not scored)"))
        elif g is not None and abs(g) > BIG_MOVE:
            _flag(t, "big-move", f"Annual revenue {g:+.0%} ({a1.label} → {a0.label}): check before trusting")
        elif g is not None:
            sig.append((W["annual_revenue"] if g > MOVE else -W["annual_revenue"] if g < -MOVE else 0,
                        f"Annual revenue {g:+.0%} ({a1.label} → {a0.label})"))

    # Internal consistency: a half-year / year owners' profit far from the sum of its own quarters means one filing
    # is wrong (verified PATELENG: H1 FY25 owners' profit Rs 1.6 cr, its two quarters Rs 48 + 81 cr).
    for p in t.periods:
        if p.kind not in ("H", "FY") or p.net_income is None:
            continue
        parts = [x for x in t.periods if x.kind == "Q" and not x.derived and x.start >= p.start and x.end <= p.end
                 and x.net_income is not None]
        need = 2 if p.kind == "H" else 4
        if len({x.end for x in parts}) == need:
            tot = sum({x.end: x.net_income for x in parts}.values())
            if abs(tot - p.net_income) > max(0.25 * abs(tot), SMALL_BASE_ABS):
                _flag(t, "inconsistent", f"{p.label} owners' profit {cr(p.net_income)} but its quarters add up to "
                                         f"{cr(tot)}: one filing is wrong" + ("; the quarters' sum is used" if p.kind == "H" else ""))
                p.net_income = tot if p.kind == "H" else p.net_income

    # Owners' share of group profit: when minority holders take most of it, group-level growth says little about
    # what shareholders of THIS company earn (verified PATELENG H1 FY25: owners Rs 1.6 cr of Rs 128 cr total).
    for p in t.periods:
        if p.kind in ("H", "FY", "Q") and p.ni_total and p.ni_total > 0 and p.net_income is not None:
            if p.net_income < 0.5 * p.ni_total:
                _flag(t, "minority", f"Owners got only {p.net_income / p.ni_total:.0%} of group profit ({p.label}): "
                                     "minority shareholders take the rest")
                sig.append((-W["profit"] / 2, f"Owners' share of profit {p.net_income / p.ni_total:.0%} ({p.label})"))
            break

    # Cash conversion: operating cash flow / net profit, latest half-year or year (cash flow is only filed then).
    # Both on the whole-group basis: operating cash flow includes subsidiaries' minority share, so it is compared
    # with total profit, not the owners' share (verified PATELENG H1 FY25: owners' Rs 1.6 cr vs total Rs 128 cr).
    for p in t.periods:
        ni = p.ni_total if p.ni_total is not None else p.net_income
        if p.kind in ("H", "FY") and p.ocf is not None and ni is not None:
            if ni > 0:
                r = p.ocf / ni
                t.ocf_ratio = r
                if t.lender:
                    sig.append((0, f"Operating cash flow / profit {r:.0%} ({p.label}; not meaningful for lenders)"))
                elif r >= 0.8:
                    sig.append((W["cash"], f"Profit turning into cash: operating cash flow {r:.0%} of profit ({p.label})"))
                elif r >= 0.5:
                    sig.append((-W["cash"] / 2, f"Weak cash conversion: operating cash flow {r:.0%} of profit ({p.label})"))
                else:
                    sig.append((-W["cash"], f"Profit not turning into cash: operating cash flow {r:.0%} of profit ({p.label})"))
            break

    # Balance sheet: only recent ones (verified: IL&FS Transportation's latest balance sheet was from 2019).
    snaps = [s for s in t.snapshots if s.assets is not None]
    ref_end = t.latest.end if t.latest else (t.periods[0].end if t.periods else None)
    if snaps and ref_end and (date.fromisoformat(ref_end) - date.fromisoformat(snaps[0].date)).days > BS_MAX_AGE_DAYS:
        _flag(t, "stale-bs", f"Latest balance sheet is from {snaps[0].date}, more than {BS_MAX_AGE_DAYS} days before "
                             f"the latest results ({ref_end}): not used")
        snaps = []
    if snaps:
        s0 = snaps[0]
        if s0.equity is not None and s0.equity < 0:
            sig.append((-W["red_flag"], f"Negative equity at {s0.date}: liabilities exceed assets"))
        elif s0.debt_to_equity is not None and s0.debt_to_equity > 1 and not t.lender:
            sig.append((-W["leverage"], f"Debt/equity {s0.debt_to_equity:.2f} at {s0.date}"))
        if s0.current_ratio is not None and s0.current_ratio < 1 and not t.lender:
            sig.append((-W["current_ratio"], f"Current ratio {s0.current_ratio:.2f}: short-term liabilities exceed short-term assets"))
    if len(snaps) >= 2 and (date.fromisoformat(snaps[0].date) - date.fromisoformat(snaps[1].date)).days > BS_MAX_GAP_DAYS:
        _flag(t, "stale-bs", f"Previous balance sheet ({snaps[1].date}) too far from the latest ({snaps[0].date}): "
                             "asset/liability direction not compared")
        snaps = snaps[:1]
    if len(snaps) >= 2:
        s0, s1 = snaps[0], snaps[1]
        ga, gl, ge = change(s0.assets, s1.assets), change(s0.liabilities, s1.liabilities), change(s0.equity, s1.equity)
        span = f"{s1.date} → {s0.date}"
        t.compare.update(assets=ga, liabilities=gl, equity=ge, bs_span=span)
        if ga is not None and ga > ACQUISITION_ASSETS:
            _flag(t, "acquisition", f"Assets {ga:+.0%} ({span}): acquisition, merger or big fund-raise? "
                                    "Year-on-year comparisons may not be like-for-like")
        if ga is not None and gl is not None:
            w = W["assets_vs_liab"]
            if ga > 0 and gl < 0:
                sig.append((w, f"Assets {ga:+.0%} while liabilities {gl:+.0%} ({span})"))
            elif ga < -MOVE and gl < -MOVE:
                # both shrinking (Accelya: assets -19%, liabilities -37%) is a smaller company, not a stronger one
                sig.append((0, f"Balance sheet shrank: assets {ga:+.0%}, liabilities {gl:+.0%} ({span})"))
            elif gl > ga + MOVE:
                sig.append((-w, f"Liabilities {gl:+.0%} grew faster than assets {ga:+.0%} ({span})"))
            elif ga > gl + MOVE and ga > 0:
                sig.append((w, f"Assets {ga:+.0%} grew faster than liabilities {gl:+.0%} ({span})"))
            elif ga > gl + MOVE:
                sig.append((0, f"Assets {ga:+.0%} fell less than liabilities {gl:+.0%} ({span})"))
        if ge is not None:
            sig.append((W["equity"] if ge > MOVE else -W["equity"] if ge < -MOVE else 0, f"Owners' equity {ge:+.0%} ({span})"))
        if s0.debt is not None and s1.debt is not None and abs(s0.debt - s1.debt) > 0.05 * max(s1.equity or 0, 1) and not t.lender:
            sig.append((W["debt"] if s0.debt < s1.debt else -W["debt"], f"Debt {'down' if s0.debt < s1.debt else 'up'} "
                                                                       f"₹{abs(s0.debt - s1.debt) / 1e7:,.0f} cr ({span})"))

    scored = [sc for sc, _ in sig]
    t.score = round(sum(scored), 1)
    red = any(sc <= -W["red_flag"] for sc in scored)
    if not sig:
        t.verdict = "INSUFFICIENT DATA"
    elif red or t.score <= DETERIORATING_MAX:
        t.verdict = "DETERIORATING"
    elif t.score >= IMPROVING_MIN and not any(sc < 0 for sc in scored):
        t.verdict = "IMPROVING"
    elif t.score >= IMPROVING_MIN:
        t.verdict = "IMPROVING (mixed)"
    elif any(sc > 0 for sc in scored) and any(sc < 0 for sc in scored):
        t.verdict = "MIXED"
    else:
        t.verdict = "STABLE"


def needs_review(t: Trend) -> list[str]:
    return [x for c, x in t.flags if c in REVIEW_FLAGS]
