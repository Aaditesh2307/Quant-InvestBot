"""Phase 6: do the v3 ratings predict returns? Point-in-time backtest and threshold calibration.

At each formation date (75 days after a quarter end, when nearly all results are filed) every company is rated by
the full v3 engine using only filings disseminated by that date, bhavcopy prices up to that date and base rates
built from data known then. The rating groups' 6M and 12M returns are compared with the top-500 cap-weighted
benchmark after round-trip costs. Thresholds are chosen on the early dates and judged on the later ones: a
candidate is adopted only if it also wins on the dates it never saw ("not by eye")."""
from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import date, timedelta
from pathlib import Path

from ..analysis import backtest as B
from ..config import load_settings
from ..nse import universe
from . import engine, growth, rules as R

GROUPS = ("BUY", "WATCH", "HOLD", "EXPENSIVE", "AVOID")
HORIZONS = ("6M", "12M")
BUY_CANDIDATES = (10, 25, 50)            # buy at or below the value at this growth percentile
EXPENSIVE_CANDIDATES = (75, 90)          # expensive at or above the value at this percentile
QUALITY_CANDIDATES = (0.6, 0.7, 0.8)


def run(conn: sqlite3.Connection, quiet: bool = False, limit: int | None = None) -> list[dict]:
    settings = load_settings()
    forms = B.formation_dates(conn)
    if not forms:
        raise RuntimeError("Not enough quarters of filings to backtest")
    B.sync_prices(conn, forms[0] - timedelta(days=45),
                  min(date.today(), forms[-1] + timedelta(days=B.HORIZONS["12M"] + 5)), quiet)
    px = B.Prices(conn)
    syms = universe.symbols(conn)[:limit] if limit else universe.symbols(conn)
    rows = []
    for f in forms:
        fd = f.isoformat()
        act = px.activity(fd)
        n0, errors = len(rows), 0
        for s in syms:
            try:
                r = engine.analyze(conn, s, None, None, settings, today=f, as_of=fd, act=act, research=True)
            except Exception:
                errors += 1
                continue
            v, d = r["v3"], r["decision"]
            vals = {int(k): x for k, x in (v["values"] or v["research_values"]).items()}
            price = r["price"]["price"]
            row = {"formed": fd, "symbol": r["company"]["symbol"], "rating": d["signal"], "rule": d["rule"],
                   "type": v["type"], "status": v["screen"]["status"], "mcap_cr": v["screen"]["mcap_cr"],
                   "price": price, "quality": r["quality"].get("score"), "trend": r["trend"]["verdict"],
                   "flags": len(v["red_flags"]), "conf": v["dq"]["confidence"],
                   "pv": {k: price / x for k, x in vals.items() if x and x > 0} if price else {}}
            for h in HORIZONS:
                end = f + timedelta(days=B.HORIZONS[h])
                row[h] = px.ret(row["symbol"], fd, end.isoformat()) if end <= date.today() and price else None
            rows.append(row)
        growth._cache.clear()
        if not quiet:
            c = {g: sum(1 for x in rows[n0:] if x["rating"] == g) for g in GROUPS + ("NOT RATED",)}
            print(f"  {fd}: {len(rows) - n0} rated ({errors} errors) " + " ".join(f"{k}={n}" for k, n in c.items()), flush=True)
    return rows


# ---------------------------------------------------------------- summary
def _bench(rows, h):
    """formation date -> top-500 cap-weighted return of tradable companies (the Nifty 500 proxy)."""
    out = {}
    by = {}
    for r in rows:
        if r[h] is not None and r["mcap_cr"] and r["status"] in ("OK", "NEEDS REVIEW"):
            by.setdefault(r["formed"], []).append(r)
    for d, g in by.items():
        top = sorted(g, key=lambda r: -r["mcap_cr"])[:500]
        if len(top) >= 50:
            out[d] = sum(r[h] * r["mcap_cr"] for r in top) / sum(r["mcap_cr"] for r in top)
    return out


def _excess(members, bench, h, cost):
    """Per-date equal-weighted excess return of a group over the benchmark, after costs."""
    by = {}
    for r in members:
        if r[h] is not None and r["formed"] in bench:
            by.setdefault(r["formed"], []).append(r[h])
    return {d: statistics.mean(xs) - cost - bench[d] for d, xs in by.items()}, sum(len(x) for x in by.values())


def _stat(per_date: dict) -> dict:
    xs = list(per_date.values())
    return {"mean": statistics.mean(xs) if xs else None, "dates": len(xs),
            "beat": sum(1 for x in xs if x > 0)}


def _split(dates):
    dates = sorted(dates)
    k = max(1, round(len(dates) * B.TRAIN_SHARE))
    return set(dates[:k]), set(dates[k:])


def _rerate(r, buy_p, exp_p, min_q, watch_p=50, ignore_history=False):
    """The rating a row would get under other thresholds (rules 5-8 only; rules 1-4 do not depend on them).
    ignore_history: rate companies stopped only by rule 3 (fewer than 3 annual filings) as if they had history."""
    if ignore_history and r["rule"] == "3" and r["pv"]:
        if r["flags"]:
            return "AVOID"
    elif r["rating"] in ("NOT RATED", "AVOID") or not r["pv"]:
        return r["rating"]
    pv = r["pv"]
    if buy_p in pv and pv[buy_p] <= 1 and (r["quality"] or 0) >= min_q and r["trend"] != "DETERIORATING":
        return "BUY"
    if exp_p in pv and pv[exp_p] >= 1:
        return "EXPENSIVE"
    if watch_p in pv and pv[watch_p] <= 1:
        return "WATCH"
    return "HOLD"


def summarise(rows: list[dict], cost: float = B.ROUND_TRIP_COST) -> dict:
    out = {"cost": cost, "dates": sorted({r["formed"] for r in rows}), "horizons": {}}
    cfg = R.config()["rules"]
    cur = (cfg["buy_percentile"], cfg["expensive_percentile"], cfg["min_quality"])
    for h in HORIZONS:
        bench = _bench(rows, h)
        if not bench:
            continue
        train, test = _split(bench)
        hz = {"benchmark_dates": len(bench), "train": sorted(train), "test": sorted(test), "groups": {}}
        for g in GROUPS:
            ex, n = _excess([r for r in rows if r["rating"] == g], bench, h, cost)
            hz["groups"][g] = {"all": _stat(ex), "train": _stat({d: x for d, x in ex.items() if d in train}),
                               "test": _stat({d: x for d, x in ex.items() if d in test}), "observations": n}
        # as if rule 3 did not exist: more dates (the XBRL history starts at FY23, so nobody has 3 years before mid-2025)
        hz["groups_ignoring_history"] = {}
        for g in GROUPS:
            ex, n = _excess([r for r in rows if _rerate(r, *cur, ignore_history=True) == g], bench, h, cost)
            hz["groups_ignoring_history"][g] = {"all": _stat(ex), "train": _stat({d: x for d, x in ex.items() if d in train}),
                                                "test": _stat({d: x for d, x in ex.items() if d in test}), "observations": n}
        # cheapness alone: price / value at median growth, quintiles among tradable companies with a value
        rated = [r for r in rows if r["rule"] not in ("1", "2", "4b") and 50 in r["pv"] and r[h] is not None
                 and r["formed"] in bench]
        qs = []
        for d in bench:
            g = sorted((r for r in rated if r["formed"] == d), key=lambda r: r["pv"][50])
            if len(g) >= 25:
                k = len(g)
                qs.append([statistics.mean(r[h] for r in g[i * k // 5:(i + 1) * k // 5]) - bench[d] for i in range(5)])
        hz["value_quintiles"] = [statistics.mean(q[i] for q in qs) for i in range(5)] if qs else None
        hz["value_quintile_dates"] = len(qs)
        # threshold grid: Buy minus Expensive spread, chosen on train dates
        grid = []
        for bp in BUY_CANDIDATES:
            for ep in EXPENSIVE_CANDIDATES:
                for mq in QUALITY_CANDIDATES:
                    lab = {id(r): _rerate(r, bp, ep, mq, ignore_history=True) for r in rows}
                    exb, nb = _excess([r for r in rows if lab[id(r)] == "BUY"], bench, h, cost)
                    exe, _ = _excess([r for r in rows if lab[id(r)] == "EXPENSIVE"], bench, h, cost)
                    def spread(ds):
                        common = [d for d in ds if d in exb and d in exe]
                        return statistics.mean(exb[d] - exe[d] for d in common) if common else None
                    grid.append({"buy_percentile": bp, "expensive_percentile": ep, "min_quality": mq,
                                 "buy_obs": nb, "train": spread(train), "test": spread(test)})
        hz["grid"] = grid
        rank = [x for x in grid if x["train"] is not None and x["buy_obs"] >= 30]
        best = max(rank, key=lambda x: x["train"]) if rank else None
        curx = next((x for x in grid if (x["buy_percentile"], x["expensive_percentile"], x["min_quality"]) == cur), None)
        adopt = bool(best and curx and best is not curx and best["test"] is not None and curx["test"] is not None
                     and best["test"] >= curx["test"] + B.ADOPT_MARGIN)
        hz["current"], hz["best_on_train"], hz["adopt"] = curx, best, adopt
        out["horizons"][h] = hz
    h6 = out["horizons"].get("6M")
    out["recommendation"] = (
        {k: h6["best_on_train"][k] for k in ("buy_percentile", "expensive_percentile", "min_quality")}
        if h6 and h6["adopt"] else None)
    return out


def write_report(rows: list[dict], summ: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "v3_rows.json").write_text(json.dumps(rows))
    (out_dir / "v3_summary.json").write_text(json.dumps(summ, indent=2, default=str))
    p = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    L = ["# Model v3 rating backtest", "",
         f"Formation dates: {', '.join(summ['dates'])}. Every company re-rated with only the data known on each date. "
         f"Returns are split/bonus-adjusted, equal-weighted within a group, minus {summ['cost']:.2%} round-trip cost, "
         "minus the top-500 cap-weighted return of the same date (Nifty 500 proxy).", ""]
    for h, hz in summ["horizons"].items():
        L += [f"## {h} horizon ({hz['benchmark_dates']} dates; train {len(hz['train'])}, test {len(hz['test'])})", "",
              "| Rating | Excess return (all) | Dates beating index | Train | Test | Observations |", "|---|---|---|---|---|---|"]
        for g, s in hz["groups"].items():
            L.append(f"| {g} | {p(s['all']['mean'])} | {s['all']['beat']}/{s['all']['dates']} | {p(s['train']['mean'])} | "
                     f"{p(s['test']['mean'])} | {s['observations']} |")
        L += ["", "As if rule 3 (3 annual filings) did not apply, so the early dates count:", "",
              "| Rating | Excess return (all) | Dates beating index | Train | Test | Observations |", "|---|---|---|---|---|---|"]
        for g, s in hz["groups_ignoring_history"].items():
            L.append(f"| {g} | {p(s['all']['mean'])} | {s['all']['beat']}/{s['all']['dates']} | {p(s['train']['mean'])} | "
                     f"{p(s['test']['mean'])} | {s['observations']} |")
        if hz["value_quintiles"]:
            L += ["", f"Cheapness alone (price ÷ value at median growth, quintile 1 = cheapest; excess before costs, "
                      f"{hz['value_quintile_dates']} dates): " + " · ".join(f"Q{i + 1} {p(x)}" for i, x in enumerate(hz["value_quintiles"]))]
        c, b = hz["current"], hz["best_on_train"]
        L += ["", "Thresholds (Buy minus Expensive excess return, rule 3 ignored so all dates count):",
              f"- current {c and (c['buy_percentile'], c['expensive_percentile'], c['min_quality'])}: train {p(c and c['train'])}, test {p(c and c['test'])}",
              f"- best on train {b and (b['buy_percentile'], b['expensive_percentile'], b['min_quality'])}: train {p(b and b['train'])}, test {p(b and b['test'])}",
              f"- decision: {'ADOPT (wins by ≥1 pp on unseen dates)' if hz['adopt'] else 'keep current thresholds'}", ""]
    path = out_dir / "V3_BACKTEST.md"
    path.write_text("\n".join(L))
    return path
