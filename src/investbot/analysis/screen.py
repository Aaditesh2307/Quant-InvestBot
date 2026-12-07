"""Turn a trend into something you could act on: is the company still trading, is it big and liquid enough to
buy and sell, what does the market charge for it, and how fresh is the data.

Every rule here comes from a reviewed failure of the plain trend list (7 Dec 2026 review):
  * merged / delisted companies were ranked (HDFC, IWEL)          -> must have traded in the last 30 days
  * penny stocks and shells ranked high on tiny numbers           -> minimum market cap and daily traded value
    (GATECH ~Rs 0.5 and Rs 0.9 cr/day, AJOONI Rs 0.2 cr/day, MHLXMIRU Rs 0.06 cr/day)
  * no price anywhere: improving companies at 45-77x earnings     -> P/E, P/B, P/tangible book, EV/EBIT
  * data two years old                                            -> freshness check; reports refuse when stale
Sector comparison is not possible offline (NSE's files carry no sector); the multiples are shown as they are."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from .trends import Trend, needs_review

DEFAULTS = {"min_mcap_cr": 500.0, "min_adtv_cr": 1.0, "traded_within_days": 30}
STATUS_ORDER = ["OK", "NEEDS REVIEW", "SMALL / ILLIQUID", "EXCLUDED", "NOT TRADED"]


@dataclass
class Screen:
    status: str = "OK"
    reasons: list[str] = field(default_factory=list)
    price: float | None = None
    price_date: date | None = None
    shares: float | None = None
    diluted_shares: float | None = None
    mcap: float | None = None
    adtv: float | None = None
    pe: float | None = None
    pb: float | None = None
    ptb: float | None = None
    tbvps_diluted: float | None = None
    ev_ebit: float | None = None
    ttm_net_income: float | None = None
    ttm_end: str | None = None
    fscore: int | None = None
    fscore_n: int | None = None
    stale: bool = False
    sector: str | None = None
    vs_sector: dict = field(default_factory=dict)     # metric -> (company value / sector median, median, n peers)


def latest_due_quarter(today: date) -> date:
    """The most recent quarter-end whose results must be filed by today (45 days; 60 after March)."""
    from ..nse.gaps import DUE_DAYS, quarter_ends
    ends = [d for d in quarter_ends(today - timedelta(days=500), today) if d + timedelta(days=DUE_DAYS[d.month]) <= today]
    return ends[-1]


def _shares(sr) -> float | None:
    for s, e in sr.durations():          # newest first
        d = sr.flow(s, e)
        paid, face = d.get("paid_up_capital"), d.get("face_value")
        if paid and face and face > 0:
            return paid / face
    return None


def _ttm(t: Trend):
    qs, seen = [], set()
    for p in t.periods:
        if p.kind == "Q" and p.end not in seen:
            seen.add(p.end)
            qs.append(p)
    qs.sort(key=lambda p: p.end, reverse=True)
    if len(qs) < 4:
        return None
    four = qs[:4]
    if (date.fromisoformat(four[0].end) - date.fromisoformat(four[3].end)).days > 300:
        return None          # not four consecutive quarters
    tot = lambda k: sum(getattr(p, k) for p in four) if all(getattr(p, k) is not None for p in four) else None
    return {"end": four[0].end, "net_income": tot("net_income"), "core": tot("core"), "interest": tot("interest")}


def screen(t: Trend, sr, act: dict, cfg: dict | None = None, today: date | None = None) -> Screen:
    cfg = {**DEFAULTS, **(cfg or {})}
    today = today or date.today()
    sc = Screen()
    comp = getattr(sr, "company", None)
    from ..nse.universe import industry
    sc.sector = industry(comp, t.symbol)
    m = act.get(t.symbol)
    window_end = (act.get("__window__") or {}).get("newest")
    if m:
        sc.price, sc.price_date, sc.adtv = m["close"], m["last_date"], m["adtv"]
    sc.shares = _shares(sr)
    q = t.latest
    if sc.shares and q and q.eps and q.net_income and q.eps > 0 and q.net_income > 0 and not q.derived:
        implied = q.net_income / q.eps          # weighted diluted shares
        sc.diluted_shares = implied if 1.0 <= implied / sc.shares <= 1.25 else sc.shares
    else:
        sc.diluted_shares = sc.shares
    if sc.price and sc.shares:
        sc.mcap = sc.price * sc.shares
    ttm = _ttm(t)
    snaps = [s for s in t.snapshots if s.assets is not None]
    s0 = snaps[0] if snaps else None
    if ttm:
        sc.ttm_end, sc.ttm_net_income = ttm["end"], ttm["net_income"]
    if sc.mcap:
        if ttm and ttm["net_income"] and ttm["net_income"] > 0:
            sc.pe = sc.mcap / ttm["net_income"]
        if s0 and s0.equity and s0.equity > 0:
            sc.pb = sc.mcap / s0.equity
            gw = (sr.stock(s0.date).get("goodwill_intangibles") or 0.0)
            tangible = s0.equity - gw
            if tangible > 0:
                sc.ptb = sc.mcap / tangible
                if sc.diluted_shares:
                    sc.tbvps_diluted = tangible / sc.diluted_shares
        if ttm and not t.lender and ttm["core"] is not None and ttm["interest"] is not None and s0:
            ebit = ttm["core"] + ttm["interest"]
            if ebit > 0:
                sc.ev_ebit = (sc.mcap + (s0.debt or 0.0) - (s0.cash or 0.0)) / ebit
    # Piotroski F-score from the last two annual statements (benchmark alongside the trend score)
    try:
        from ..providers.nse_provider import from_series
        from . import metrics, quality
        f = from_series(sr)
        if len(f.annuals) >= 2:
            ps = quality.piotroski(metrics.history(f), f)
            if ps:
                sc.fscore, sc.fscore_n = ps["score"], ps["evaluated"]
    except Exception:
        pass
    # freshness
    if q:
        sc.stale = date.fromisoformat(q.end) < latest_due_quarter(today)
    # status (worst applicable wins)
    statuses = []
    traded = m and window_end and (window_end - m["last_date"]).days <= cfg["traded_within_days"]
    delisted_now = comp is not None and not comp.listed and not cfg.get("point_in_time")   # backtest: no hindsight
    if not traded or delisted_now:
        why = "not in NSE's current equity list" if delisted_now else "no trades in the last 30 days"
        statuses.append(("NOT TRADED", f"Not tradable: {why} (merged, delisted or suspended)"))
    if t.excluded:
        statuses.append(("EXCLUDED", t.excluded))
    small = []
    if sc.mcap is not None and sc.mcap < cfg["min_mcap_cr"] * 1e7:
        small.append(f"market cap ₹{sc.mcap / 1e7:,.0f} cr < ₹{cfg['min_mcap_cr']:,.0f} cr")
    if m and sc.adtv is not None and sc.adtv < cfg["min_adtv_cr"] * 1e7:
        small.append(f"traded ₹{sc.adtv / 1e7:,.2f} cr/day < ₹{cfg['min_adtv_cr']:,.0f} cr")
    if m and sc.mcap is None:
        small.append("market cap unknown (share count not filed)")
    if small:
        statuses.append(("SMALL / ILLIQUID", "Too small or illiquid to trade: " + "; ".join(small)))
    rv = needs_review(t)
    if rv:
        statuses.append(("NEEDS REVIEW", "Check before trusting: " + " | ".join(rv)))
    if statuses:
        worst = max(statuses, key=lambda x: STATUS_ORDER.index(x[0]))
        sc.status = worst[0]
        sc.reasons = [r for _, r in statuses]
    return sc


def sector_relative(screens: list[Screen], min_peers: int = 5) -> None:
    """P/E, P/B, EV/EBIT against the median of tradable companies in the same Nifty industry (in place)."""
    import statistics
    by = {}
    for s in screens:
        if s.sector and s.status in ("OK", "NEEDS REVIEW"):
            by.setdefault(s.sector, []).append(s)
    for sector, peers in by.items():
        for m in ("pe", "pb", "ev_ebit"):
            vals = [getattr(p, m) for p in peers if getattr(p, m) is not None and getattr(p, m) > 0]
            if len(vals) < min_peers:
                continue
            med = statistics.median(vals)
            for p in peers:
                v = getattr(p, m)
                if v is not None and v > 0:
                    p.vs_sector[m] = (v / med, med, len(vals))


def freshness(trends: list[Trend], today: date | None = None) -> dict:
    """Is the dataset current? Uses the latest quarter of each company vs the latest quarter due by today."""
    today = today or date.today()
    due = latest_due_quarter(today)
    ends = sorted(date.fromisoformat(t.latest.end) for t in trends if t.latest)
    if not ends:
        return {"due": due, "latest": None, "stale": True, "quarters_behind": None}
    typical = ends[len(ends) // 2]
    behind = max(0, round(((due - typical).days) / 91.3))
    return {"due": due, "latest": typical, "stale": behind >= 1, "quarters_behind": behind}
