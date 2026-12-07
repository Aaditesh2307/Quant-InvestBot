"""Every ingested NSE XBRL fact for one company, on ONE statement basis, latest-disseminated value winning.
Shared by the valuation provider (annual periods) and the trend analysis (every period and balance-sheet date)."""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from .mapping import MAPS, PATTERN_FIELDS, SUM_FIELDS


class NoFilings(LookupError):
    pass


@dataclass
class Series:
    symbol: str
    name: str
    fmt: str
    consolidated: bool
    filings: dict            # xbrl_url -> nse_filings row
    dur: dict                # (element, start, end) -> [(disseminated, value)]
    inst: dict               # (element, end) -> [(disseminated, value)]
    notes: list = field(default_factory=list)
    restated: set = field(default_factory=set)

    @property
    def maps(self):
        return MAPS.get(self.fmt, MAPS["INDAS"])

    def _latest(self, obs, label):
        obs = sorted(obs)
        vals = [v for _, v in obs]
        big = max(abs(v) for v in vals)
        if big > 0 and max(vals) - min(vals) > 0.01 * big:
            self.restated.add(label)
        return obs[-1][1]

    def durations(self) -> list[tuple[str, str]]:
        """Every (start, end) period with at least one mapped P&L fact, newest first."""
        dmap = self.maps[0]
        els = {e for cands, _ in dmap.values() for e in cands}
        return sorted({(s, e) for (el, s, e) in self.dur if el in els}, key=lambda p: (p[1], p[0]), reverse=True)

    def instants(self) -> list[str]:
        """Every balance-sheet date that has total assets (or bank capital), newest first."""
        imap = self.maps[1]
        keys = imap.get("total_assets", ([], 0))[0] + imap.get("capital", ([], 0))[0]
        return sorted({e for (el, e) in self.inst if el in keys}, reverse=True)

    def flow(self, start: str, end: str) -> dict:
        d = {}
        for k, (cands, _) in self.maps[0].items():
            found = []
            for el in cands:
                obs = self.dur.get((el, start, end))
                if obs:
                    found.append(self._latest(obs, f"{k} {start}..{end}"))
                    if k not in SUM_FIELDS:
                        break
            d[k] = sum(found) if found else None
        if self.fmt != "BANKING":
            for k, pattern in PATTERN_FIELDS.items():
                rx = re.compile(pattern)
                vals = [self._latest(obs, f"{k} {end}") for (el, s0, e0), obs in self.dur.items()
                        if s0 == start and e0 == end and rx.match(el)]
                d[k] = sum(vals) if vals else None
        return d

    def stock(self, end: str) -> dict:
        i = {}
        for k, (cands, _) in self.maps[1].items():
            found = []
            for el in cands:
                obs = self.inst.get((el, end))
                if obs:
                    found.append(self._latest(obs, f"{k} @{end}"))
                    if k not in SUM_FIELDS:
                        break
            i[k] = sum(found) if found else None
        return i

    def filed_for(self, end: str) -> str | None:
        return max((f["disseminated"] or "" for f in self.filings.values() if f["period_ended"] == end), default=None) or None


def days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days + 1


# Elements that are not money amounts: never rescaled by the unit repair.
_NON_MONEY = re.compile(r"PerShare|FaceValue|NumberOf|Ratio|Percent|Coverage|Days|ScripCode|Shares\b|SharesHeld|Weighted")
_REV = ("RevenueFromOperations", "Income", "TotalIncome", "InterestEarned")


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return None if not n else (xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2)


def unit_errors(rows, chosen) -> dict:
    """Filings whose money amounts are off by an exact power of ten (lakhs entered as crores or the reverse),
    found by comparing each filing with the company's other filings.

    Verified case: PFC's Dec-2023 filing declares 'Lakhs' but holds crore figures: paid-up capital Rs 33.0 cr vs
    Rs 3,300.1 cr in every other filing (exactly 100x), revenue 100x low, EPS and face value correct. The
    declared rounding level cannot be trusted, so the evidence is internal consistency:
      * paid-up equity capital within 5% of 10^k times the company's median (capital rarely changes and
        never by exactly 10x/100x/1000x), AND
      * revenue per day pointing to the same power of ten (within a factor of 4), when revenue is filed.
    Returns {xbrl_url: k} meaning divide that filing's money amounts by 10^k."""
    import math
    cap, rev = {}, {}
    for f in rows:
        u = f["xbrl_url"]
        el, v = f["element"], f["value"]
        if not v:
            continue
        if el == "PaidUpValueOfEquityShareCapital":
            key = f["end_date"] or "", f["start_date"] or ""
            if u not in cap or key > cap[u][0]:       # the filing's own latest context
                cap[u] = (key, abs(v))
        elif el in _REV and not f["instant"] and f["end_date"] == chosen[u]["period_ended"] and f["start_date"]:
            d = days(f["start_date"], f["end_date"])
            if d > 0 and v > 0:
                cur = rev.get(u)
                if cur is None or d < cur[0]:      # the filing's own shortest period (the quarter)
                    rev[u] = (d, v / d)
    out = {}
    cap = {u: x[1] for u, x in cap.items() if x[1] > 0}
    if len(cap) < 3:
        return out
    # Reference = the largest group of filings whose capital agrees to within a factor of 2 (an order of magnitude
    # cluster). Tie -> the group holding the most recent filing (companies correct errors; verified BOHRAIND:
    # four filings at Rs 14 lakh crore of capital, i.e. 10^5 too big, then four correct ones).
    order = sorted(cap, key=lambda u: math.log10(cap[u]))
    clusters, cur = [], [order[0]]
    for a, b in zip(order, order[1:]):
        if math.log10(cap[b]) - math.log10(cap[a]) < 0.3:
            cur.append(b)
        else:
            clusters.append(cur)
            cur = [b]
    clusters.append(cur)
    recency = lambda u: (chosen[u]["period_ended"] or "", chosen[u]["disseminated"] or "")
    ref = max(clusters, key=lambda c: (len(c), max(recency(u) for u in c)))
    if len(ref) < 2:
        return out
    mc = _median([cap[u] for u in ref])
    mr = _median([rev[u][1] for u in ref if u in rev])
    for u, c in cap.items():
        if u in ref:
            continue
        r = c / mc
        k = round(math.log10(r))
        off = abs(r / 10 ** k - 1)
        if k == 0 or off > 0.20:
            continue
        rr = rev[u][1] / mr / 10 ** k if (u in rev and mr) else None
        if off <= 0.05:
            # capital is an exact power of ten off: accept unless revenue clearly disagrees
            if rr is not None and not (0.25 <= rr <= 4):
                continue
        elif rr is None or not (0.5 <= rr <= 2):
            continue   # capital also changed (share issue): need revenue to confirm the same power of ten
        out[u] = k
    return out


def _months_back(iso: str, n: int) -> str:
    """Last day of the month n months before the month of iso (quarter-ends: 2025-03-31, 3 -> 2024-12-31)."""
    d = date.fromisoformat(iso)
    y, m = d.year, d.month - n
    while m <= 0:
        y, m = y - 1, m + 12
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return (nxt - timedelta(days=1)).isoformat()


def mislabelled_quarters(rows) -> dict:
    """{(xbrl_url, start, end): true_start} for a last quarter filed under a six-month context.

    Verified: Balkrishna's FY2025 annual filing reports its Jan-Mar 2025 quarter (Rs 2,752 cr) under an Oct 2024-Mar
    2025 context next to the full year (Rs 10,447 cr); the nine months were Rs 7,695 cr: 10,447 - 7,695 = 2,752.
    Read as a half-year it would be compared with real half-years and look like a collapse. 242 filings of 99
    companies had this. The test: in a filing that also holds a full year ending the same day, a ~6-month revenue
    equal to the year minus the 9-month year-to-date (any filing; within 2%), or below 35% of the year (a real
    second half is about half the year)."""
    rev_el = ("RevenueFromOperations", "Income")
    by_url = defaultdict(dict)
    ytd = {}
    for f in rows:
        if f["element"] in rev_el and not f["instant"] and f["start_date"] and f["value"] is not None:
            by_url[f["xbrl_url"]][(f["start_date"], f["end_date"])] = f["value"]
            ytd[(f["start_date"], f["end_date"])] = f["value"]
    out = {}
    for u, per in by_url.items():
        for (s, e), v in per.items():
            if not 175 <= days(s, e) <= 190:
                continue
            fy = next(((s0, fv) for (s0, e0), fv in per.items() if e0 == e and 350 <= days(s0, e0) <= 380), None)
            if not fy or not fy[1] or fy[1] <= 0:
                continue
            nine = ytd.get((fy[0], _months_back(e, 3)))
            quarter = (nine is not None and abs(fy[1] - nine - v) <= 0.02 * fy[1]) or (nine is None and 0 < v < 0.35 * fy[1])
            if quarter:
                out[(u, s, e)] = (date.fromisoformat(_months_back(e, 3)) + timedelta(days=1)).isoformat()
    return out


def load(conn: sqlite3.Connection, symbol: str, as_of: str | None = None) -> Series:
    """as_of (ISO date): only filings NSE had published by then (point-in-time, for backtests)."""
    from .universe import resolve
    conn.row_factory = sqlite3.Row
    comp = resolve(conn, symbol)
    syms = comp.aliases if comp else [symbol.upper()]
    sym = comp.symbol if comp else symbol.upper()
    filings = conn.execute(f"SELECT * FROM nse_filings WHERE status='ok' AND symbol IN ({','.join('?' * len(syms))})"
                           + (" AND substr(disseminated, 1, 10) <= ?" if as_of else ""),
                           (*syms, as_of) if as_of else syms).fetchall()
    if not filings:
        raise NoFilings(f"No ingested NSE XBRL filings for {sym}. Import a results CSV first (menu option 1, or `investbot nse-ingest <csv>`).")
    fmts = [f["fmt"] for f in filings]
    fmt = max(set(fmts), key=fmts.count)
    # ONE basis for every period so the history is comparable: consolidated if it covers the latest period.
    latest_end = max(f["period_ended"] for f in filings)
    has_cons = any(f["consolidated"] == 1 and f["period_ended"] == latest_end for f in filings)
    chosen = {f["xbrl_url"]: f for f in filings if f["consolidated"] == (1 if has_cons else 0)}
    notes = [f"NSE XBRL filings ({'consolidated' if has_cons else 'standalone'}), format {fmt}; {len(chosen)} filings used."]
    if comp and comp.formerly:
        notes.append(f"Filings under former symbol(s) {', '.join(comp.formerly)} included (same company).")
    if not has_cons and any(f["consolidated"] for f in filings):
        notes.append("Consolidated filings exist but not for the latest period; standalone used for the periods it covers.")
    # Basis switch: a company that stopped (3M India, 2024) or started (ABB, 2025) consolidating would lose every
    # year before the switch. Periods the chosen basis does not cover come from the other basis; its figures never
    # override the chosen basis (a group with large subsidiaries that switches shows up in the continuity check).
    covered = {f["period_ended"] for f in chosen.values()}
    secondary = {f["xbrl_url"]: f for f in filings if f["xbrl_url"] not in chosen and f["period_ended"] not in covered}
    if secondary:
        ends = sorted({f["period_ended"] for f in secondary.values()})
        notes.append(f"Basis switch: {len(ends)} earlier period(s) ({ends[0]} to {ends[-1]}) only filed "
                     f"{'standalone' if has_cons else 'consolidated'}; used to extend the history (not like-for-like if "
                     "subsidiaries are material).")
        chosen = {**chosen, **secondary}
    rows = conn.execute(f"SELECT * FROM xbrl_facts WHERE dimensional=0 AND value IS NOT NULL "
                        f"AND xbrl_url IN ({','.join('?' * len(chosen))})", tuple(chosen)).fetchall()
    fix = unit_errors(rows, chosen)
    for u, k in fix.items():
        f = chosen[u]
        notes.append(f"Unit error repaired: {f['period_ended']} {f['relating_to']} filing's amounts were 10^{k:+d} off the "
                     f"company's other filings (declared rounding not trustworthy); divided by 10^{k}.")
    relabel = mislabelled_quarters(rows)
    for (u, s, e), s_new in relabel.items():
        notes.append(f"Period label repaired: the {chosen[u]['period_ended']} filing labels its last quarter {s} to {e}; "
                     f"its figures are the quarter {s_new} to {e} (they equal the year minus the nine months)")
    dur, inst = defaultdict(list), defaultdict(list)
    rows = sorted(rows, key=lambda f: f["xbrl_url"] in secondary)          # chosen-basis facts first
    primary_keys = set()
    for f in rows:
        u = f["xbrl_url"]
        key = (f["element"], f["end_date"]) if f["instant"] else (f["element"], f["start_date"], f["end_date"])
        if u in secondary:
            if key in primary_keys:
                continue
        else:
            primary_keys.add(key)
        when = chosen[u]["disseminated"] or ""
        v = f["value"]
        if u in fix and not _NON_MONEY.search(f["element"]):
            v = v / 10 ** fix[u]
        if f["instant"]:
            inst[(f["element"], f["end_date"])].append((when, v))
        else:
            s = relabel.get((u, f["start_date"], f["end_date"]), f["start_date"])
            dur[(f["element"], s, f["end_date"])].append((when, v))
    latest = max(chosen.values(), key=lambda f: (f["period_ended"], f["disseminated"] or ""))
    name = conn.execute("SELECT text FROM xbrl_facts WHERE xbrl_url=? AND element='NameOfTheCompany' LIMIT 1",
                        (latest["xbrl_url"],)).fetchone()
    sr = Series(sym, name["text"] if name else latest["company_name"], fmt, has_cons, chosen, dur, inst, notes)
    sr.unit_fixes = {chosen[u]["period_ended"]: k for u, k in fix.items()}
    sr.company = comp
    return sr
