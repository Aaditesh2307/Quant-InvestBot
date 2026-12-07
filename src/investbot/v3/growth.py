"""Principle 3: work out the growth the price assumes, and judge it against a realistic range.

A single growth guess drove v2's answer and was wrong both ways: 6% for Accelya while EPS fell 9% a year, 0% for
Groww while profit grew 72%. Here the range comes from two sources of evidence:

  * base rates: what companies of the same size and recent growth went on to achieve. Built from our own NSE
    history (every listed company, point-in-time when given as_of). The design asks for 5-year forward growth
    bucketed by 3-year prior growth; our filings start in FY2023 (with FY2022 comparatives), so today the forward
    window is up to 3 years and prior growth is 1 year. Published US base rates (Mauboussin) were not used: they
    are real-dollar US figures and would understate Indian nominal growth. The table widens automatically as
    filings accumulate (HORIZON / PRIOR below).
  * the company's own record: trailing-12-month growth, 3- and 5-year growth and a trend line through all years.

  blend: w = min(years / 7, 1) x consistency (1 - variation of its yearly growth, kept in 0..1)
         each percentile = w x company estimate + (1 - w) x base-rate percentile"""
from __future__ import annotations

import bisect
import math
import sqlite3
import statistics
from dataclasses import dataclass, field

SIZE_CR = [500, 5_000, 50_000]                 # revenue buckets: <500, 500-5k, 5k-50k, >50k crore
PRIOR = [0.0, 0.10, 0.20, 0.40]                # prior-growth buckets: <0, 0-10, 10-20, 20-40, >40%
PCTS = list(range(5, 100, 5))                  # stored percentiles
MAX_HORIZON = 5                                # forward years: the design's 5; today's filings allow 2
MIN_OBS = 800                                  # observations with a known prior year needed to use a horizon
MIN_CELL = 30
_cache: dict = {}


def _bucket(x, edges):
    return bisect.bisect_right(edges, x)


def _pct_list(xs):
    xs = sorted(xs)
    n = len(xs)
    return [xs[min(n - 1, max(0, round(p / 100 * (n - 1))))] for p in PCTS]


def annual_revenues(conn: sqlite3.Connection, as_of: str | None = None) -> dict:
    """symbol -> [(fy_end, revenue)] oldest first, one basis per company (the one with more years)."""
    q = ("SELECT f.symbol, f.consolidated, x.end_date, x.value, f.disseminated FROM xbrl_facts x JOIN nse_filings f "
         "USING(xbrl_url) WHERE x.element IN ('RevenueFromOperations','Income') AND x.dimensional=0 AND f.status='ok' "
         "AND x.value IS NOT NULL AND julianday(x.end_date) - julianday(x.start_date) BETWEEN 350 AND 380")
    args = ()
    if as_of:
        q += " AND substr(f.disseminated,1,10) <= ?"
        args = (as_of,)
    per = {}
    for sym, cons, end, v, when in conn.execute(q, args):
        d = per.setdefault(sym, {}).setdefault(cons, {})
        if end not in d or (when or "") > d[end][0]:
            d[end] = (when or "", v)
    out = {}
    for sym, bases in per.items():
        best = max(bases.values(), key=len)
        out[sym] = sorted((e, v) for e, (_, v) in best.items())
    return out


def base_rates(conn: sqlite3.Connection, as_of: str | None = None) -> dict:
    """{"cells": {(size, prior): [p5..p95]}, "size": {size: [...]}, "all": [...], "n": {...}, "horizon": k}."""
    key = as_of or "now"
    if key in _cache:
        return _cache[key]
    revs = annual_revenues(conn, as_of)
    by_k = {}         # horizon -> [(size bucket, prior bucket or None, forward annual growth)]
    for sym, ser in revs.items():
        ys = [(e, v) for e, v in ser if v and v > 0]
        for i, (e0, r0) in enumerate(ys):
            if r0 < 1e7:                       # below Rs 1 cr growth rates are noise
                continue
            prior = ys[i - 1][1] if i > 0 else None
            pb = _bucket(r0 / prior - 1, PRIOR) if prior and prior > 0 else None
            for k in range(1, MAX_HORIZON + 1):
                if i + k < len(ys):
                    g = (ys[i + k][1] / r0) ** (1 / k) - 1
                    by_k.setdefault(k, []).append((_bucket(r0 / 1e7, SIZE_CR), pb, g))
    # the longest forward horizon that still has enough companies with a known prior year
    ks = [k for k, o in by_k.items() if sum(1 for x in o if x[1] is not None) >= MIN_OBS]
    k = max(ks) if ks else (max(by_k) if by_k else 0)
    obs = by_k.get(k, [])
    cells, size, n = {}, {}, {}
    for o in obs:
        size.setdefault(o[0], []).append(o[2])
        if o[1] is not None:
            cells.setdefault((o[0], o[1]), []).append(o[2])
    res = {"cells": {k: _pct_list(v) for k, v in cells.items() if len(v) >= MIN_CELL},
           "size": {k: _pct_list(v) for k, v in size.items() if len(v) >= MIN_CELL},
           "all": _pct_list([o[2] for o in obs]) if obs else None,
           "n": {**{f"{k}": len(v) for k, v in cells.items()}, **{f"size{k}": len(v) for k, v in size.items()}, "all": len(obs)},
           "horizon": k, "as_of": as_of}
    _cache[key] = res
    return res


SIZE_LABEL = ["revenue under Rs 500 cr", "revenue Rs 500-5,000 cr", "revenue Rs 5,000-50,000 cr", "revenue above Rs 50,000 cr"]
PRIOR_LABEL = ["shrinking", "growing 0-10%", "growing 10-20%", "growing 20-40%", "growing over 40%"]


@dataclass
class GrowthRange:
    pct: dict                    # {10: g, 25: g, 50: g, 75: g, 90: g} blended
    base: list                   # base-rate percentiles p5..p95 of the peer group
    peer_group: str
    company_estimate: float | None
    estimates: dict              # name -> value
    weight: float                # w on the company's own record
    consistency: float | None
    years: int
    cap: float | None = None     # reinvestment-consistency cap
    cap_note: str = ""
    notes: list = field(default_factory=list)

    def at(self, p: int) -> float:
        g = self.pct[p]
        return min(g, self.cap) if self.cap is not None else g


def _cagr(a, b, years):
    return (b / a) ** (1 / years) - 1 if a and b and a > 0 and b > 0 and years > 0 else None


def company_record(revenues: list, ttm_growth: float | None) -> tuple[dict, float | None, int]:
    """revenues newest first [(end, value)]. Returns (estimates, consistency, years)."""
    ys = [(e, v) for e, v in revenues if v and v > 0][::-1]       # oldest first
    est = {}
    if ttm_growth is not None:
        est["trailing 12 months"] = ttm_growth
    n = len(ys)
    if n >= 4:
        est["3-year"] = _cagr(ys[-4][1], ys[-1][1], 3)
    if n >= 6:
        est["5-year"] = _cagr(ys[-6][1], ys[-1][1], 5)
    if n >= 3:
        xs = list(range(n))
        ls = [math.log(v) for _, v in ys]
        mx, my = statistics.mean(xs), statistics.mean(ls)
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ls)) / sum((x - mx) ** 2 for x in xs)
        est["trend line"] = math.exp(slope) - 1
    elif n == 2:
        est["latest year"] = ys[1][1] / ys[0][1] - 1
    yearly = [b / a - 1 for (_, a), (_, b) in zip(ys, ys[1:])]
    consistency = None
    if len(yearly) >= 2:
        m = statistics.mean(yearly)
        sd = statistics.pstdev(yearly)
        consistency = max(0.0, min(1.0, 1 - (sd / abs(m) if abs(m) > 1e-9 else 9.0)))
    elif len(yearly) == 1:
        consistency = 0.5
    return {k: v for k, v in est.items() if v is not None}, consistency, n


def growth_range(conn, revenues: list, ttm_growth: float | None, as_of: str | None = None) -> GrowthRange:
    br = base_rates(conn, as_of)
    ys = [(e, v) for e, v in revenues if v and v > 0]
    size = _bucket((ys[0][1] if ys else 0) / 1e7, SIZE_CR)
    prior = _bucket(ys[0][1] / ys[1][1] - 1, PRIOR) if len(ys) >= 2 else None
    base, group = None, ""
    if prior is not None and (size, prior) in br["cells"]:
        base, group = br["cells"][(size, prior)], f"{SIZE_LABEL[size]}, {PRIOR_LABEL[prior]} last year"
    elif size in br["size"]:
        base, group = br["size"][size], SIZE_LABEL[size]
    elif br["all"]:
        base, group = br["all"], "all listed companies"
    est, consistency, years = company_record(revenues, ttm_growth)
    comp = statistics.median(est.values()) if est else None
    w = min(years / 7, 1.0) * (consistency if consistency is not None else 0.0) if comp is not None else 0.0
    pct = {}
    for p in (10, 25, 50, 75, 90):
        b = base[PCTS.index(p) if p in PCTS else 0] if base else (comp or 0.0)
        pct[p] = w * (comp if comp is not None else b) + (1 - w) * b
    notes = [f"Base rates: {br['horizon']}-year forward revenue growth of listed companies ({group}); "
             f"own record weighted {w:.0%}"]
    return GrowthRange(pct, base or [], group, comp, est, w, consistency, years, notes=notes)


def percentile_of(g: float, gr: GrowthRange) -> float | None:
    """Where growth g sits in the blended range, 10..90 (None outside)."""
    pts = [(p, gr.pct[p]) for p in (10, 25, 50, 75, 90)]
    if g <= pts[0][1]:
        return 10.0 if g == pts[0][1] else None
    for (p0, g0), (p1, g1) in zip(pts, pts[1:]):
        if g <= g1:
            return p0 + (p1 - p0) * ((g - g0) / (g1 - g0) if g1 > g0 else 0)
    return None


def share_reaching(g: float, base: list) -> float | None:
    """Share of the peer group whose forward growth was >= g (from the stored percentiles)."""
    if not base:
        return None
    below = bisect.bisect_left(base, g)
    return 1 - below / len(base) if below < len(base) else 0.0


def solve_implied(value_fn, price: float, lo: float = -0.20, hi: float = 0.60) -> float | None:
    """Starting growth g* with value_fn(g*) = price. Value need not rise with growth (when returns are below the
    discount rate, or growth exceeds the return on capital, more growth lowers value), so the first crossing on a
    1-point grid is refined by bisection. None if no growth rate in lo..hi gives the price."""
    grid = [lo + i * 0.01 for i in range(int(round((hi - lo) / 0.01)) + 1)]
    try:
        vals = [value_fn(g) - price for g in grid]
    except (ZeroDivisionError, OverflowError, ValueError):
        return None
    for (g0, f0), (g1, f1) in zip(zip(grid, vals), zip(grid[1:], vals[1:])):
        if f0 == 0:
            return g0
        if f0 * f1 < 0:
            a, b, fa = g0, g1, f0
            for _ in range(60):
                m = (a + b) / 2
                fm = value_fn(m) - price
                if (fm < 0) == (fa < 0):
                    a, fa = m, fm
                else:
                    b = m
            return (a + b) / 2
    return None


def value_reach(value_fn, lo: float = -0.20, hi: float = 0.60) -> tuple[float, float, float, float]:
    """(lowest value, growth at it, highest value, growth at it) over the growth grid."""
    grid = [lo + i * 0.01 for i in range(int(round((hi - lo) / 0.01)) + 1)]
    vals = [(value_fn(g), g) for g in grid]
    (vmin, gmin), (vmax, gmax) = min(vals), max(vals)
    return vmin, gmin, vmax, gmax


def plain_line(g: float | None, gr: GrowthRange, g_term: float, reach: tuple | None = None, price: float | None = None,
               returns: float | None = None, returns_name: str = "capital") -> str:
    if g is None:
        if reach and price is not None:
            vmin, gmin, vmax, gmax = reach
            if price > vmax:
                return (f"No growth rate justifies the price: at a {returns:.0%} return on {returns_name}, the value peaks at "
                        f"Rs {vmax:,.0f} (at {gmax:.0%} growth). The price assumes returns well above the company's record."
                        if returns is not None else f"No growth rate justifies the price (value peaks at Rs {vmax:,.0f}).")
            if price < vmin:
                return (f"Price is below the value even with {'earnings' if returns_name == 'equity' else 'operating profit'} "
                        f"shrinking 20% a year at first (value at least Rs {vmin:,.0f}).")
        return "The price could not be matched to a growth rate."
    share = share_reaching(g, gr.base)
    if share is None:
        rarity = ""
    elif share >= 0.95:
        rarity = " Almost every company of this size and recent growth did at least that."
    elif share < 0.05:
        rarity = " Fewer than 1 in 20 companies of this size and recent growth reached that."
    else:
        rarity = f" Companies of this size and recent growth reached that about {round(share * 10)} time(s) in 10."
    return f"Price assumes about {g:.0%} growth a year to start, fading to {g_term:.0%} by year 10." + rarity
