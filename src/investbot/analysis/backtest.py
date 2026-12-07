"""Does the trend score predict anything? Point-in-time backtest on NSE's own data.

Method (no look-ahead):
  * Formation dates: 75 days after each quarter-end (by then nearly every company has filed that quarter).
  * On each formation date every company is scored with ONLY the filings NSE had published by that date
    (nse_filings.disseminated), and screened with the prices and traded value of the 30 days before it
    (market cap >= Rs 500 cr, traded >= Rs 1 cr a day, traded in the last 30 days). Companies that were later
    delisted are kept: they were investable then (no survivorship filter from today's equity list).
  * Forward return: from the formation date to +3 months (the next formation) and +12 months, chained from
    NSE's daily bhavcopy as CLOSE / PREV_CLOSE (NSE adjusts PREV_CLOSE for splits and bonuses on the ex-date).
    Price return only: dividends are not included. A company that stops trading keeps its last price.
  * Compared: trend-score quintiles, IMPROVING vs DETERIORATING, Piotroski F-score high (7-9) vs low (0-3),
    each against the equal-weighted average of all screened companies on the same date.

Limits, stated in the report: ~7 formation dates (filings start Mar-2023), overlapping 12-month windows,
superseded original filings are not stored (a revision published later is invisible before its date)."""
from __future__ import annotations

import csv
import sqlite3
import statistics
from bisect import bisect_left, bisect_right
from datetime import date, timedelta
from pathlib import Path

from ..config import PROJECT_ROOT

FORMATION_LAG = 75
HORIZONS = {"3M": 91, "6M": 182, "12M": 365}
# Round-trip cost of buying and later selling a stock (delivery): STT 0.1% + 0.1%, stamp duty 0.015%, exchange +
# SEBI ~0.007%, GST on charges, plus slippage ~0.25% a side for mid/small caps. Brokerage 0 (discount broker).
ROUND_TRIP_COST = 0.0075
# Candidate signal weights scored side by side; chosen on the earlier dates only, then checked on the later ones.
VARIANTS = {
    "current": {},
    "equal (v1)": {k: 1.0 for k in ("revenue", "profit", "margin", "cash", "annual_revenue", "assets_vs_liab",
                                    "equity", "debt", "leverage", "current_ratio", "loss")} | {"red_flag": 2.0},
    "profit+cash heavy": {"profit": 3.0, "cash": 2.5, "revenue": 1.0, "margin": 1.0, "assets_vs_liab": 0.5,
                          "equity": 0.25, "debt": 0.25},
    "no balance sheet": {"assets_vs_liab": 0.0, "equity": 0.0, "debt": 0.0, "leverage": 0.0, "current_ratio": 0.0},
    "margin+cash": {"margin": 2.0, "cash": 2.5, "profit": 1.5, "revenue": 0.5},
}
TRAIN_SHARE = 0.6
ADOPT_MARGIN = 0.01   # weights must beat the current ones by >= 1 pp (6M Q5-Q1) on the unseen dates


# ---------------------------------------------------------------- daily prices (one table, filled from bhavcopies)
UDIFF_FROM = date(2024, 7, 8)   # NSE's UDiFF bhavcopy (with ISIN) starts here; older days use sec_bhavdata_full
UDIFF_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"


def init_prices(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS bhav_daily (day TEXT, symbol TEXT, series TEXT, close REAL, prev REAL, value REAL,
                                           PRIMARY KEY (day, symbol));
    CREATE TABLE IF NOT EXISTS bhav_days (day TEXT PRIMARY KEY, status TEXT);""")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(bhav_daily)")}
    if "isin" not in cols:   # keyed by ISIN: a renamed company keeps one price history (review item)
        conn.execute("ALTER TABLE bhav_daily ADD COLUMN isin TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS bhav_daily_isin ON bhav_daily(isin, day)")


def _load_udiff(conn, path: Path) -> int:
    """UDiFF bhavcopy (zip): equity rows (series EQ/BE/BZ/SM/ST) with ISIN."""
    import io
    import zipfile
    from ..providers.nse_bhavcopy import SERIES_PRIORITY
    z = zipfile.ZipFile(path)
    text = z.read(z.namelist()[0]).decode("utf-8-sig")
    best = {}
    rows = csv.reader(io.StringIO(text))
    hdr = [h.strip() for h in next(rows)]
    ix = {h: i for i, h in enumerate(hdr)}
    for r in rows:
        if len(r) < len(hdr) or r[ix["SctySrs"]].strip() not in SERIES_PRIORITY or r[ix["FinInstrmTp"]].strip() != "STK":
            continue
        try:
            close, prev = float(r[ix["ClsPric"]]), float(r[ix["PrvsClsgPric"]])
            value = float(r[ix["TtlTrfVal"]] or 0)
        except ValueError:
            continue
        sym, ser, isin, day = r[ix["TckrSymb"]].strip().upper(), r[ix["SctySrs"]].strip(), r[ix["ISIN"]].strip(), r[ix["TradDt"]].strip()
        cur = best.get(sym)
        if cur is None or SERIES_PRIORITY.index(ser) < SERIES_PRIORITY.index(cur[1]):
            best[sym] = (day, ser, close, prev, value, isin or None)
    conn.executemany("INSERT OR REPLACE INTO bhav_daily (day, symbol, series, close, prev, value, isin) VALUES (?,?,?,?,?,?,?)",
                     [(d, s, ser, c, p, v, i) for s, (d, ser, c, p, v, i) in best.items()])
    return len(best)


def backfill_isin(conn) -> int:
    """ISIN for rows loaded from the older format: from the symbol's ISIN on UDiFF days, else NSE's equity list."""
    from ..nse.universe import listed_equities
    m = {s: i for s, i in conn.execute("SELECT symbol, isin FROM bhav_daily WHERE isin IS NOT NULL GROUP BY symbol")}
    for s, i in listed_equities().items():
        m.setdefault(s, i)
    rows = [(i, s) for s, i in m.items() if i]
    conn.executemany("UPDATE bhav_daily SET isin=? WHERE symbol=? AND isin IS NULL", rows)
    conn.commit()
    return len(rows)


def _load_day(conn, path: Path) -> int:
    from ..providers.nse_bhavcopy import SERIES_PRIORITY
    best = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = csv.reader(fh)
        hdr = [h.strip() for h in next(rows)]
        ix = {h: i for i, h in enumerate(hdr)}
        for r in rows:
            r = [c.strip() for c in r]
            if len(r) < len(hdr) or r[ix["SERIES"]] not in SERIES_PRIORITY:
                continue
            try:
                close, prev = float(r[ix["CLOSE_PRICE"]]), float(r[ix["PREV_CLOSE"]])
                value = float(r[ix["TURNOVER_LACS"]]) * 1e5
                day = date.fromisoformat(_iso(r[ix["DATE1"]]))
            except ValueError:
                continue
            sym, ser = r[ix["SYMBOL"]].upper(), r[ix["SERIES"]]
            cur = best.get(sym)
            if cur is None or SERIES_PRIORITY.index(ser) < SERIES_PRIORITY.index(cur[1]):
                best[sym] = (day.isoformat(), ser, close, prev, value)
    conn.executemany("INSERT OR REPLACE INTO bhav_daily VALUES (?,?,?,?,?,?)",
                     [(d, s, ser, c, p, v) for s, (d, ser, c, p, v) in best.items()])
    return len(best)


def _iso(s: str) -> str:
    from datetime import datetime
    return datetime.strptime(s, "%d-%b-%Y").date().isoformat()


def sync_prices(conn: sqlite3.Connection, start: date, end: date, quiet: bool = False) -> None:
    """Download and store every trading day's bhavcopy between start and end (once; holidays remembered).
    The CSVs are deleted after loading except the last 40 days (used for today's prices)."""
    from ..nse.fetch import FetchError, fetch
    from ..providers.nse_bhavcopy import CACHE, URL
    init_prices(conn)
    done = {r[0] for r in conn.execute("SELECT day FROM bhav_days")}
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    todo = [d for d in days if d.weekday() < 5 and d.isoformat() not in done]
    keep_after = date.today() - timedelta(days=40)
    for i, d in enumerate(todo, 1):
        local = CACHE / f"sec_bhavdata_full_{d:%d%m%Y}.csv"
        try:
            if d >= UDIFF_FROM:
                p = fetch(UDIFF_URL.format(d=d), CACHE / "udiff", delay=0.5, retries=1, expect="zip")
                n = _load_udiff(conn, p)
            else:
                p = local if local.exists() else fetch(URL.format(d=d), CACHE, delay=0.25, retries=1, expect="csv")
                n = _load_day(conn, p)
            conn.execute("INSERT OR REPLACE INTO bhav_days VALUES (?, 'ok')", (d.isoformat(),))
            if d < keep_after:
                p.unlink(missing_ok=True)
        except FetchError:
            n = 0
            if (date.today() - d).days > 3:
                conn.execute("INSERT OR REPLACE INTO bhav_days VALUES (?, 'holiday')", (d.isoformat(),))
        if i % 20 == 0 or i == len(todo):
            conn.commit()
            if not quiet:
                print(f"  prices: {i}/{len(todo)} days ({d})", flush=True)
    conn.commit()
    backfill_isin(conn)


class Prices:
    """Split/bonus-adjusted price level per symbol (product of CLOSE / PREV_CLOSE), plus raw close and traded value."""

    def __init__(self, conn: sqlite3.Connection):
        self.days, self.level, self.close, self.value = {}, {}, {}, {}
        rows = conn.execute("SELECT coalesce(isin, symbol) k, day, close, prev, value, symbol FROM bhav_daily "
                            "ORDER BY k, day")
        cur, lvl = None, 1.0
        self.key = {}                         # symbol -> ISIN (latest seen)
        self.syms = {}                        # ISIN -> every symbol it traded under
        for sym, day, close, prev, value, ticker in rows:
            self.key[ticker] = sym
            self.syms.setdefault(sym, set()).add(ticker)
            if sym != cur:
                cur, lvl = sym, 1.0
                self.days[sym], self.level[sym], self.close[sym], self.value[sym] = [], [], [], []
            elif prev and prev > 0 and close and close > 0:
                lvl *= close / prev
            self.days[sym].append(day)
            self.level[sym].append(lvl)
            self.close[sym].append(close)
            self.value[sym].append(value or 0.0)
        alld = sorted({d for ds in self.days.values() for d in ds})
        self.trading_days = alld

    def at(self, sym: str, d: str):
        """(index, day) of the last trading day on or before d."""
        sym = self.key.get(sym, sym)
        ds = self.days.get(sym)
        if not ds:
            return None
        i = bisect_right(ds, d) - 1
        return None if i < 0 else i

    def activity(self, d: str, window: int = 30) -> dict:
        """Same shape as nse_bhavcopy.activity(), as of date d."""
        lo = (date.fromisoformat(d) - timedelta(days=window)).isoformat()
        td = self.trading_days[bisect_left(self.trading_days, lo):bisect_right(self.trading_days, d)]
        n = len(td)
        out = {}
        for sym, ds in self.days.items():
            a, b = bisect_left(ds, lo), bisect_right(ds, d)
            if b <= a:
                continue
            x = {"close": self.close[sym][b - 1], "last_date": date.fromisoformat(ds[b - 1]), "series": "EQ",
                 "days_traded": b - a, "trading_days": n, "adtv": sum(self.value[sym][a:b]) / n if n else 0.0}
            for t in self.syms.get(sym, {sym}):     # every symbol of the ISIN (renames)
                out[t] = x
        out["__window__"] = {"files": n, "newest": date.fromisoformat(td[-1]) if td else None}
        return out

    def ret(self, sym: str, d0: str, d1: str):
        i0, i1 = self.at(sym, d0), self.at(sym, d1)
        if i0 is None or i1 is None:
            return None
        k = self.key.get(sym, sym)
        return self.level[k][i1] / self.level[k][i0] - 1


# ---------------------------------------------------------------- the backtest
def formation_dates(conn) -> list[date]:
    ends = [date.fromisoformat(r[0]) for r in conn.execute(
        "SELECT period_ended FROM nse_filings WHERE status='ok' GROUP BY 1 HAVING COUNT(DISTINCT symbol) > 1000 ORDER BY 1")]
    today = date.today()
    return [e + timedelta(days=FORMATION_LAG) for e in ends if e + timedelta(days=FORMATION_LAG + 91) <= today]


def run(conn: sqlite3.Connection, cfg: dict | None = None, quiet: bool = False) -> list[dict]:
    from ..nse import series, universe
    from . import trends as T
    from .screen import screen
    cfg = {**(cfg or {}), "point_in_time": True}
    forms = formation_dates(conn)
    if not forms:
        raise RuntimeError("Not enough quarters of filings to backtest")
    sync_prices(conn, forms[0] - timedelta(days=45), min(date.today(), forms[-1] + timedelta(days=HORIZONS["12M"] + 5)), quiet)
    px = Prices(conn)
    syms = universe.symbols(conn)
    base_w = dict(T.W)
    rows = []
    for f in forms:
        fd = f.isoformat()
        act = px.activity(fd)
        n0 = len(rows)
        for s in syms:
            try:
                sr = series.load(conn, s, as_of=fd)
                t = T.build(sr)
                sc = screen(t, sr, act, cfg, today=f)
                vs = {}
                for name, w in VARIANTS.items():
                    if not w:
                        vs[name] = t.score
                        continue
                    T.W.update(w)
                    try:
                        vs[name] = T.build(sr).score
                    finally:
                        T.W.clear(); T.W.update(base_w)
            except Exception:
                continue
            if t.latest is None:
                continue
            row = {"formed": fd, "symbol": t.symbol, "verdict": t.verdict, "score": t.score, "status": sc.status,
                   "fscore": sc.fscore, "fscore_n": sc.fscore_n, "latest": t.latest.end, "mcap_cr": sc.mcap and sc.mcap / 1e7,
                   **{f"score:{k}": v for k, v in vs.items()}}
            for h, n in HORIZONS.items():
                end = f + timedelta(days=n)
                row[h] = px.ret(t.symbol, fd, end.isoformat()) if end <= date.today() and sc.price else None
            rows.append(row)
        if not quiet:
            ok = sum(1 for r in rows[n0:] if r["status"] == "OK")
            print(f"  {fd}: {len(rows) - n0} companies scored, {ok} investable", flush=True)
    return rows


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return (sum(xs) / len(xs), len(xs)) if xs else (None, 0)


def _groups(rows, h):
    """formation date -> investable rows with a return at horizon h (dates with >= 50 companies)."""
    out = {}
    for r in rows:
        if r["status"] == "OK" and r[h] is not None:
            out.setdefault(r["formed"], []).append(r)
    return {d: g for d, g in out.items() if len(g) >= 50}


def _benchmarks(grp, h):
    ew = statistics.mean(r[h] for r in grp)
    top = sorted((r for r in grp if r["mcap_cr"]), key=lambda r: -r["mcap_cr"])[:500]
    cw = (sum(r[h] * r["mcap_cr"] for r in top) / sum(r["mcap_cr"] for r in top)) if top else None
    return ew, cw


def _quintile_spread(grp, h, key):
    g = sorted((r for r in grp if r.get(key) is not None), key=lambda r: r[key])
    k = len(g)
    qs = [g[i * k // 5:(i + 1) * k // 5] for i in range(5)]
    return [statistics.mean(r[h] for r in q) for q in qs]


def summarise(rows: list[dict], cost: float = ROUND_TRIP_COST) -> dict:
    ok = [r for r in rows if r["status"] == "OK"]
    forms = sorted({r["formed"] for r in rows})
    n_train = max(1, round(len(forms) * TRAIN_SHARE))
    train, test = set(forms[:n_train]), set(forms[n_train:])
    out = {"forms": forms, "train": sorted(train), "test": sorted(test), "n_ok": len(ok), "cost": cost, "by": {}}
    for h in HORIZONS:
        G = _groups(rows, h)
        res = {"quintiles": [], "verdict": {}, "fscore": {}, "per_date": [], "variants": {}}
        qsum = [[] for _ in range(5)]
        for fd, grp in sorted(G.items()):
            ew, cw = _benchmarks(grp, h)
            q = _quintile_spread(grp, h, "score")
            for i, x in enumerate(q):
                qsum[i].append(x - cost - ew)
            imp = _mean([r[h] for r in grp if r["verdict"] == "IMPROVING"])[0]
            det = _mean([r[h] for r in grp if r["verdict"] == "DETERIORATING"])[0]
            res["per_date"].append({"formed": fd, "n": len(grp), "universe": ew, "top500_cw": cw,
                                    "q5": q[4] - cost, "q5_minus_q1": q[4] - q[0],
                                    "imp_minus_det": None if imp is None or det is None else imp - det,
                                    "set": "train" if fd in train else "test"})
        res["quintiles"] = [(statistics.mean(x) if x else None, len(x)) for x in qsum]
        for v in ("IMPROVING", "IMPROVING (mixed)", "STABLE", "MIXED", "DETERIORATING"):
            ex = [r[h] - cost - _benchmarks(grp, h)[0] for fd, grp in G.items() for r in grp if r["verdict"] == v]
            res["verdict"][v] = _mean(ex)
        for lab, lo, hi in (("F 7-9", 7, 9), ("F 4-6", 4, 6), ("F 0-3", 0, 3)):
            ex = [r[h] - cost - _benchmarks(grp, h)[0] for fd, grp in G.items() for r in grp
                  if r["fscore"] is not None and (r["fscore_n"] or 0) >= 7 and lo <= r["fscore"] <= hi]
            res["fscore"][lab] = _mean(ex)
        # Piotroski as a ranking, same quintile test as the trend score
        fs = [_quintile_spread([r for r in grp if r["fscore"] is not None and (r["fscore_n"] or 0) >= 7], h, "fscore")
              for grp in G.values() if sum(1 for r in grp if r["fscore"] is not None) >= 50]
        res["piotroski_q5_minus_q1"] = _mean([x[4] - x[0] for x in fs])[0] if fs else None
        for name in VARIANTS:
            key = f"score:{name}"
            sp = {fd: (lambda q: q[4] - q[0])(_quintile_spread(grp, h, key)) for fd, grp in G.items()
                  if sum(1 for r in grp if r.get(key) is not None) >= 50}
            tr = [x for d, x in sp.items() if d in train]
            te = [x for d, x in sp.items() if d in test]
            res["variants"][name] = {"train": _mean(tr), "test": _mean(te),
                                     "train_wins": f"{sum(1 for x in tr if x > 0)}/{len(tr)}",
                                     "test_wins": f"{sum(1 for x in te if x > 0)}/{len(te)}"}
        pd = [x["q5_minus_q1"] for x in res["per_date"]]
        res["q5_beats_q1"] = f"{sum(1 for x in pd if x > 0)}/{len(pd)}"
        out["by"][h] = res
    # weight choice: best Q5-Q1 on TRAIN dates at 6 months; then judged once on TEST dates
    v6 = out["by"]["6M"]["variants"]
    best = max(v6, key=lambda k: (v6[k]["train"][0] if v6[k]["train"][0] is not None else -9))
    cur_test, best_test = v6["current"]["test"][0], v6[best]["test"][0]
    wins = lambda k, part: int(v6[k][f"{part}_wins"].split("/")[0])
    # Switch only on a real margin: >= 1 percentage point better on the unseen dates AND winning at least as many
    # dates in both periods. A 0.2-point edge over a handful of dates is noise (overfitting).
    adopt = (best != "current" and best_test is not None and cur_test is not None
             and best_test - cur_test >= ADOPT_MARGIN
             and wins(best, "train") >= wins("current", "train") and wins(best, "test") >= wins("current", "test"))
    out["weights"] = {"chosen_on_train": best, "train_spread": v6[best]["train"][0], "test_spread": best_test,
                      "current_test_spread": cur_test, "adopt": adopt, "weights": VARIANTS[best]}
    return out


def write_report(rows: list[dict], summ: dict, out_dir: Path) -> Path:
    import json
    from ..reports.render import render_html, render_markdown
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "backtest_rows.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    p = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    wt = summ["weights"]
    blocks = [("h1", "Does the trend score predict returns? (point-in-time backtest)"),
              ("p", f"Formation dates: {', '.join(summ['forms'])} (75 days after each quarter-end). "
                    f"{summ['n_ok']:,} company-dates passed the investability screen at the time (market cap ≥ ₹500 cr, "
                    "≥ ₹1 cr traded a day, traded in the previous 30 days; companies later delisted are included). "
                    "Returns: price only (no dividends), split/bonus adjusted from NSE's PREV_CLOSE, keyed by ISIN. "
                    f"Bucket returns are net of a {summ['cost']:.2%} round-trip cost (STT, stamp duty, exchange charges, "
                    "slippage) and shown as excess over the equal-weighted investable universe. 'Top-500 cap-weighted' "
                    "is the closest offline stand-in for the Nifty 500 (the index levels are not in the bhavcopy)."),
              ("h2", "Which weights? (chosen on early dates, checked once on later dates)"),
              ("p", f"Training dates: {', '.join(summ['train'])}. Test dates (not used for the choice): "
                    f"{', '.join(summ['test']) or 'none'}."),
              ("table", ["Weights", "6M Q5−Q1, train", "Train dates won", "6M Q5−Q1, test", "Test dates won"],
               [[k, p(v["train"][0]), v["train_wins"], p(v["test"][0]), v["test_wins"]]
                for k, v in summ["by"]["6M"]["variants"].items()]),
              ("p", f"Best on training dates: **{wt['chosen_on_train']}**. On the test dates it scored "
                    f"{p(wt['test_spread'])} vs the current weights' {p(wt['current_test_spread'])}: "
                    + ("adopted (written to reports/backtest/recommended_weights.json, used by `investbot trends`)."
                       if wt["adopt"] else f"current weights kept (a switch needs ≥ {ADOPT_MARGIN:.0%} points better on the "
                       "unseen dates and at least as many dates won: smaller edges are noise)."))]
    for h, res in summ["by"].items():
        blocks += [("h2", f"{h} forward return"),
                   ("table", ["Trend-score quintile", "Avg excess return after costs", "Dates"],
                    [[f"Q{i + 1}{' (lowest score)' if i == 0 else ' (highest score)' if i == 4 else ''}", p(m), str(n)]
                     for i, (m, n) in enumerate(res["quintiles"])]),
                   ("p", f"Highest quintile beat lowest on {res['q5_beats_q1']} formation dates. Piotroski F-score "
                         f"ranked the same way: Q5 − Q1 {p(res['piotroski_q5_minus_q1'])}."),
                   ("table", ["Verdict", "Avg excess return after costs", "Company-dates"], [[v, p(m), f"{n:,}"] for v, (m, n) in res["verdict"].items()]),
                   ("table", ["Piotroski benchmark", "Avg excess return after costs", "Company-dates"], [[v, p(m), f"{n:,}"] for v, (m, n) in res["fscore"].items()]),
                   ("table", ["Formed", "Set", "Investable", "Equal-weighted", "Top-500 cap-weighted", "Top quintile (after costs)", "Q5 − Q1", "Improving − Deteriorating"],
                    [[x["formed"], x["set"], f"{x['n']:,}", p(x["universe"]), p(x["top500_cw"]), p(x["q5"]), p(x["q5_minus_q1"]), p(x["imp_minus_det"])] for x in res["per_date"]])]
    blocks.append(("p", "Limits: few formation dates (filings start in 2023), 6- and 12-month windows overlap, no dividends; "
                        "a filing revised later is visible only from its revision date. Evidence, not proof."))
    (out_dir / "BACKTEST.md").write_text(render_markdown(blocks))
    if wt["adopt"]:
        (out_dir / "recommended_weights.json").write_text(json.dumps({"variant": wt["chosen_on_train"], "weights": wt["weights"],
                                                                       "test_spread_6m": wt["test_spread"],
                                                                       "current_test_spread_6m": wt["current_test_spread"]}, indent=1))
    else:
        (out_dir / "recommended_weights.json").unlink(missing_ok=True)
    path = out_dir / "BACKTEST.html"
    path.write_text(render_html(blocks, "Backtest"))
    return path


# ---------------------------------------------------------------- paper portfolio: today's calls, judged later
def paper_snapshot(conn: sqlite3.Connection, results, day: date | None = None) -> int:
    """Record today's investable IMPROVING / DETERIORATING calls with today's price (once per day)."""
    day = (day or date.today()).isoformat()
    conn.execute("""CREATE TABLE IF NOT EXISTS paper_signals (day TEXT, symbol TEXT, verdict TEXT, score REAL,
                    price REAL, price_date TEXT, fscore INTEGER, PRIMARY KEY (day, symbol))""")
    rows = [(day, r.trend.symbol, r.trend.verdict, r.trend.score, r.screen.price,
             r.screen.price_date.isoformat() if r.screen.price_date else None, r.screen.fscore)
            for r in results if r.screen.status == "OK" and r.trend.verdict in ("IMPROVING", "DETERIORATING") and r.screen.price]
    conn.executemany("INSERT OR IGNORE INTO paper_signals VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()
    return len(rows)


def paper_report(conn: sqlite3.Connection) -> list[tuple]:
    """Per snapshot day: average return since then of IMPROVING vs DETERIORATING calls (raw close, latest bhavcopy)."""
    from ..providers import nse_bhavcopy
    try:
        latest = nse_bhavcopy.load(nse_bhavcopy.latest_file())
    except Exception:
        return []
    out = []
    for day, in conn.execute("SELECT DISTINCT day FROM paper_signals ORDER BY day"):
        agg = {}
        for sym, v, price in conn.execute("SELECT symbol, verdict, price FROM paper_signals WHERE day=?", (day,)):
            now = latest.get(sym)
            if now and price:
                agg.setdefault(v, []).append(now[0] / price - 1)
        out.append((day, {v: (sum(x) / len(x), len(x)) for v, x in agg.items()}))
    return out


def default_out() -> Path:
    return PROJECT_ROOT / "reports" / "backtest"
