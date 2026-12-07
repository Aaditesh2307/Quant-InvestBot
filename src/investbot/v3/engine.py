"""Model v3: every company passes the five steps in the same order, then the rulebook rates it.

analyze() returns the same top-level shape as v2's engine (decision / valuation / quality / company / price), so
the run store, the reports and the dashboard read it unchanged; v3-only detail is under "v3"."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

from ..analysis import metrics, owner_earnings, quality as Q, trends, valuation as V2
from ..analysis.screen import screen
from ..nse import series
from ..providers.nse_provider import from_series
from . import checks, classify, growth as G, inputs as I, rules as R, value as VAL

PCTS = (10, 25, 50, 75, 90)
_activity: dict = {}


def activity(download: bool = False) -> dict:
    """Bhavcopy trading activity of the last 30 days (prices, traded value), loaded once per process."""
    if "act" not in _activity:
        from ..providers import nse_bhavcopy
        try:
            _activity["act"] = nse_bhavcopy.activity(30, download=download)
        except Exception:
            _activity["act"] = {"__window__": {"files": 0, "newest": None}}
    return _activity["act"]


def _ttm_growth(t) -> float | None:
    qs, seen = [], set()
    for p in t.periods:
        if p.kind == "Q" and p.end not in seen and p.revenue is not None:
            seen.add(p.end)
            qs.append(p)
    qs.sort(key=lambda p: p.end, reverse=True)
    if len(qs) < 8 or (date.fromisoformat(qs[0].end) - date.fromisoformat(qs[7].end)).days > 660:
        return None
    now, before = sum(p.revenue for p in qs[:4]), sum(p.revenue for p in qs[4:8])
    return now / before - 1 if before > 0 else None


def _discount_rate(bt, hist, growth_profile, settings) -> tuple[float, str]:
    v = settings["valuation"]
    tiers = v["risk_tiers"]
    losses = any((h.get("net_income") or 0) < 0 for h in hist)
    if bt.type in ("lender", "financial"):      # leverage is their raw material: tier on losses only
        return (tiers["risky_rate"], "risky: a loss year") if losses else (tiers["default_rate"], "default")
    rp = V2.risk_profile(hist, growth_profile, v, None) if hist else None
    return (rp["discount_rate"], rp["tier"]) if rp else (tiers["default_rate"], "default")


def _lender_checks(sr, f) -> list[dict]:
    """Return on assets, bad-loan and capital ratios where filed (bank format)."""
    out = []
    def latest(el):
        obs = [(k, v) for k, v in sr.dur.items() if k[0] == el] + [(k, v) for k, v in sr.inst.items() if k[0] == el]
        if not obs:
            return None
        k, v = max(obs, key=lambda kv: kv[0][-1])
        return sorted(v)[-1][1]
    a = f.annuals[0] if f.annuals else None
    roa = (a.net_income / a.total_assets) if a and a.net_income is not None and a.total_assets else None
    out.append(Q._check("Return on assets", roa, Q._ge(roa, 0.01), ">= 1%"))
    gnpa = latest("PercentageOfGrossNpa")
    if gnpa is not None:
        g = gnpa / 100 if gnpa > 1 else gnpa
        out.append(Q._check("Gross bad-loan ratio", g, Q._le(g, 0.05), "<= 5% of loans"))
    cet1 = latest("CET1Ratio")
    if cet1 is not None:
        c = cet1 / 100 if cet1 > 1 else cet1
        out.append(Q._check("Core capital ratio (CET1)", c, Q._ge(c, 0.11), ">= 11%"))
    return out


def analyze(conn: sqlite3.Connection, symbol: str, price: float | None, price_date: str | None, settings: dict,
            today: date | None = None, as_of: str | None = None, act: dict | None = None,
            now: datetime | None = None, price_source: str = "nse-bhavcopy", research: bool = False) -> dict:
    """research=True (backtest only): keep the value range of a young company in v3.research_values, so the
    backtest can test the value signal on dates before three annual filings exist. The rating is unchanged."""
    today = today or date.today()
    now = now or datetime.now(timezone.utc)
    cfg = R.config()
    sr = series.load(conn, symbol, as_of=as_of)
    f = from_series(sr)
    t = trends.build(sr)
    act = act if act is not None else activity()
    sc = screen(t, sr, act, {**settings.get("screen", {}), **({"point_in_time": True} if as_of else {})}, today)
    if price is None:
        price, price_date = sc.price, (sc.price_date.isoformat() if sc.price_date else None)
    # 1. data
    bt = classify.classify(sr, f.annuals, f.industry)
    dq = checks.run(sr, lender=bt.type == "lender", today=today, conn=conn)
    # 2. inputs and quality, by business type
    x = I.build(sr, f, t, dq, lender=bt.type == "lender")
    hist = metrics.history(f) if f.annuals else []
    gp = metrics.growth_profile(hist) if hist else {}
    r, tier = _discount_rate(bt, hist, gp, settings)
    oe = owner_earnings.compute(f, settings["valuation"]["normalize_years"]) if hist and bt.type not in ("lender", "financial") else None
    qual = Q.buffett_checklist(hist, gp, oe, settings["quality"], bt.type in ("lender", "financial")) if hist else Q.skipped("no annual statements")
    if bt.type == "lender" and hist:
        qual = {**qual, "checks": qual["checks"] + _lender_checks(sr, f)}
    qual = classify.filter_checklist(qual, bt) if hist else qual
    # 3 and 4. growth range, value range, implied growth
    model, model_err = VAL.build_model(bt, x, cfg, r)
    gr = G.growth_range(conn, x.revenues, _ttm_growth(t), as_of)
    values, implied, implied_pct, line, raw = {}, None, None, "", {}
    if model:
        cap, cap_note = VAL.reinvestment_cap(model, x, cfg)
        gr.cap, gr.cap_note = cap, cap_note
        raw = {p: model.per_share(gr.at(p)) for p in PCTS}
        if max(raw.values()) <= 0:
            model_err = (f"equity value is negative at every growth rate in the range: debt Rs {x.debt / 1e7:,.0f} cr and "
                         f"minority Rs {x.minority / 1e7:,.0f} cr exceed the value of current operating profit "
                         f"(Rs {model.base / 1e7:,.0f} cr a year){'; earnings after the ' + dq.history_break + ' change are not yet a full year' if dq.history_break else ''}")
        else:
            values = dict(zip(PCTS, sorted(raw.values())))   # conservative = lower value, also when growth destroys value
            # the 90th-percentile value ignores the funding cap (a company can raise what it reinvests). The Expensive
            # test uses the percentile in rating_rules.toml (75th since the backtest of 7 Dec 2026, capped like the
            # backtest that chose it)
            optimistic = max(model.per_share(gr.pct[p]) for p in PCTS)
            values[90] = max(values[90], optimistic)
        if price and not model_err:
            implied = G.solve_implied(model.per_share, price)
            implied_pct = G.percentile_of(implied, gr) if implied is not None else None
            reach = G.value_reach(model.per_share) if implied is None else None
            line = G.plain_line(implied, gr, cfg["value"]["terminal_growth"], reach, price, model.returns,
                                "equity" if model.kind in ("lender", "financial") else "capital")
    research_values = dict(values) if research else {}
    if bt.young:
        values = {}                            # design: no fair value for a young company, only implied growth
    flags, unchecked = R.red_flags(f, x, bt, price, t, conn=conn, sr=sr, today=today)
    tradable = (sc.status in ("OK", "NEEDS REVIEW"),
                " | ".join(sc.reasons) if sc.status not in ("OK", "NEEDS REVIEW") else "")
    d = R.decide(dq=dq, tradable=tradable, young=bt.young, flags=flags, model_error=model_err, price=price,
                 values=values, quality=qual, trend_verdict=t.verdict, implied_line=line)
    # --- result (v2-compatible shape)
    buy_p, exp_p = cfg["rules"]["buy_percentile"], cfg["rules"]["expensive_percentile"]
    rated = d.rating not in ("NOT RATED",)
    lv = {}
    if values and price:
        lv = {"fair_value": values[50], "buy_below": values[buy_p], "sell_above": values[exp_p],
              "value_low": values[25], "value_high": values[75],
              "margin_of_safety": (values[buy_p] - price) / values[buy_p] if rated and values[buy_p] > 0 else None}
    status = ("UNKNOWN" if not values or not price else "UNDERVALUED" if price <= values[25]
              else "OVERVALUED" if price >= values[75] else "FAIRLY VALUED")
    reasons = [f"Rule {d.rule}: {d.reason}"] + d.reasons
    if line and d.rule not in (3, 6):
        reasons.append(line)
    company = {"symbol": sr.symbol, "exchange": "NSE", "name": sr.name, "sector": f.sector, "industry": f.industry,
               "currency": "INR", "is_financial": bt.type in ("lender", "financial"), "basis": f.basis,
               "source": "nse-xbrl", "fetched_at": now.isoformat(),
               "latest_period": f.annuals[0].period_end.isoformat() if f.annuals else None, "notes": f.notes,
               "type": bt.label, "type_reason": f"{bt.reason} ({bt.source})"}
    return {
        "model_version": settings.get("model_version"),
        "run_at": now.isoformat(),
        "company": company,
        "price": {"price": price, "as_of": price_date, "source": price_source, "currency": "INR"},
        "data_quality": [{"level": "warning", "code": fl.check, "message": f"{fl.check.replace('_', ' ')} ({fl.period}): {fl.detail}"}
                         for fl in dq.failures],
        "history": hist, "growth": gp, "per_share": {}, "multiples": {"pe": sc.pe, "pb": sc.pb, "ev_ebit": sc.ev_ebit},
        "owner_earnings": oe,
        "valuation": {"available": bool(values), "method": bt.method, "reason": model_err,
                      "values": {str(k): v for k, v in values.items()}},
        "reverse_dcf_growth": implied,
        "quality": qual,
        "piotroski": Q.piotroski(hist, f) if len(hist) >= 2 else None,
        "trend": {"verdict": t.verdict, "score": t.score, "as_of": t.latest.label if t.latest else None},
        "decision": {"signal": d.rating, "status": d.detail if d.rating == "NOT RATED" else status,
                     "confidence": dq.confidence, "reasons": reasons, "levels": lv, "rule": str(d.rule),
                     "rule_text": R.RULES[d.rule]},
        "v3": {
            "type": bt.label, "type_source": bt.source, "type_reason": bt.reason, "method": bt.method,
            "dq": {"score": dq.score, "confidence": dq.confidence, "stale": dq.stale, "failures": dq.summary(),
                   "failure_rows": [[fl.period, fl.check, fl.detail] for fl in dq.failures],
                   "restated_years": dq.restated_years, "history_break": dq.history_break},
            "screen": {"status": sc.status, "reasons": sc.reasons, "mcap_cr": sc.mcap and sc.mcap / 1e7,
                       "adtv_cr": sc.adtv and sc.adtv / 1e7, "pe": sc.pe, "pb": sc.pb},
            "inputs": {k: getattr(x, k) for k in ("revenue_ttm", "ebit_ttm", "ni_ttm", "ttm_end", "ttm_note", "tax_rate",
                                                  "tax_note", "nopat", "nopat_note", "roic", "roic_years", "roe", "roe_years",
                                                  "equity", "minority", "debt", "cash", "bs_date", "shares",
                                                  "reinvestment_rate", "payout", "notes")},
            "model": None if not model else {"kind": model.kind, "base": model.base, "base_note": model.base_note,
                                             "returns": model.returns, "returns_note": model.returns_note,
                                             "discount_rate": r, "tier": tier, "terminal_growth": model.g_term,
                                             "bridge": model.bridge(), "book_per_share": model.book_per_share,
                                             "justified_pb": (values[50] / model.book_per_share) if values and model.kind == "lender"
                                             and model.book_per_share else None},
            "growth": {"pct": {str(p): gr.pct[p] for p in PCTS}, "used": {str(p): gr.at(p) for p in PCTS},
                       "peer_group": gr.peer_group, "company_estimate": gr.company_estimate, "estimates": gr.estimates,
                       "weight": gr.weight, "consistency": gr.consistency, "years": gr.years, "cap": gr.cap,
                       "cap_note": gr.cap_note, "notes": gr.notes},
            "values": {str(k): v for k, v in values.items()}, "values_by_growth": {str(k): v for k, v in raw.items()},
            "implied_growth": implied, "implied_percentile": implied_pct, "plain_line": line,
            "research_values": {str(k): x for k, x in research_values.items()},
            "red_flags": flags, "not_checked": unchecked, "rule": str(d.rule), "rule_text": R.RULES[d.rule],
        },
        "assumptions": {"settings": settings, "rating_rules": cfg},
    }
