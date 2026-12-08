"""Company report for a model-v3 result: the rule that set the rating first, then the value range, the growth the
price assumes, data confidence with the failing checks, and every input, so any number can be traced."""
from __future__ import annotations

from .render import DISCLAIMER, cr, mult, num, pct, rs


def build_blocks_v3(r: dict, prev: dict | None = None) -> list[tuple]:
    c, p, d, v = r["company"], r["price"], r["decision"], r["v3"]
    lv = d.get("levels") or {}
    vals = {int(k): x for k, x in (v.get("values") or {}).items()}
    label = d["signal"] + (f": {d['status']}" if d["signal"] == "NOT RATED" else "")
    b: list[tuple] = [("h1", f"{c['name']} (NSE:{c['symbol']})"),
                      ("p", f"Run {r['run_at'][:19]} UTC · model v{r['model_version']} · type **{v['type']}** "
                            f"({v['type_reason']}) · {c.get('industry') or 'industry not in NSE index list'}")]
    b.append(("signal", label, f"rule {d['rule']}: {d['rule_text']}", f"{v['dq']['confidence']} ({v['dq']['score']:.0f}/100)"))
    b.append(("list", d["reasons"]))
    if vals:
        from ..v3.rules import config
        rc = config()["rules"]
        bp, ep = rc["buy_percentile"], rc["expensive_percentile"]
        price = p["price"]
        b.append(("table", ["Price", "Value range (25th–75th pct growth)", "Middle (50th)", f"Buy at or below ({bp}th)",
                            f"Expensive at or above ({ep}th)", f"Margin of safety at {bp}th"],
                  [[rs(price), f"{rs(vals[25], 0)} – {rs(vals[75], 0)}", rs(vals[50], 0), rs(vals[bp], 0), rs(vals[ep], 0),
                    pct(lv.get("margin_of_safety")) if d["signal"] != "NOT RATED" else "—"]]))
    if v.get("plain_line"):
        b.append(("p", f"**Growth the price assumes:** {v['plain_line']}"
                       + (f" That is the {v['implied_percentile']:.0f}th percentile of this company's growth range."
                          if v.get("implied_percentile") is not None else "")))
    if prev:
        b.append(("h2", "Change since last run"))
        b.append(("table", ["", "Previous", "Now"], [["Run", prev["run_at"][:10], r["run_at"][:10]],
                                                     ["Rating", prev["signal"], d["signal"]],
                                                     ["Price", rs(prev["price"]), rs(p["price"])],
                                                     ["Middle value", rs(prev["fair_value"]), rs(lv.get("fair_value"))]]))
    # 1. data
    dq = v["dq"]
    b.append(("h2", f"1. Data: confidence {dq['confidence']} ({dq['score']:.0f}/100)"))
    b.append(("p", "Accounting identities checked on every company: quarters add up to the year, balance sheet balances, "
                   "EPS matches profit, declared units, unit sanity, restatements, derived quarters, freshness, signs and "
                   "ranges, entity continuity. Each failure lowers the score (more for recent periods)."))
    b.append(("list", dq["failures"] or ["All checks passed."]))
    if c.get("notes"):
        b.append(("p", "Notes from loading the filings:"))
        b.append(("list", c["notes"]))
    # 2. type
    b.append(("h2", f"2. Business type: {v['type']}"))
    b.append(("p", f"Method: {v['method']}. Decided by {v['type_source']}: {v['type_reason']}."))
    q = r["quality"]
    if q.get("checks"):
        b.append(("p", f"**Quality checklist for this type: {q['passed']}/{q['evaluated']} judged checks passed "
                       f"({pct(q['score'], 0)})**" + (f"; not used for this type: {', '.join(q.get('skipped_for_type') or [])}"
                                                      if q.get("skipped_for_type") else "")))
        def fmt(ch):
            n = ch["name"].lower()
            if ch["value"] is None:
                return "—"
            if "coverage" in n:
                return mult(ch["value"])
            if ("equity" in n and "return" not in n and "roe" not in n) or "cv" in n:
                return num(ch["value"])
            return pct(ch["value"])
        b.append(("table", ["Check", "Value", "Rule", "Result"],
                  [[ch["name"], fmt(ch), ch["rule"], "N/A" if ch["passed"] is None else "PASS" if ch["passed"] else
                    ("FAIL (critical)" if ch.get("critical") else "FAIL")] for ch in q["checks"]]))
    if v.get("red_flags") or v.get("not_checked"):
        b.append(("p", "**Red flags:**"))
        b.append(("list", (v.get("red_flags") or ["none fired"]) + [f"not checked: {x}" for x in v.get("not_checked") or []]))
    # 3. growth
    g = v["growth"]
    b.append(("h2", "3. Growth range"))
    b.append(("p", f"Peer group for base rates: {g['peer_group']}. Company's own record: "
                   + (", ".join(f"{k} {pct(x)}" for k, x in g["estimates"].items()) or "none")
                   + f" → estimate {pct(g['company_estimate'])}, weighted {pct(g['weight'], 0)} "
                     f"(years {g['years']}, consistency {num(g['consistency'])})."))
    if g.get("cap_note"):
        b.append(("p", f"Funding check: {g['cap_note']}."))
    b.append(("table", ["Percentile", "Growth (blended)", "Growth used", "Value / share"],
              [[f"{k}th", pct(g["pct"][k]), pct(g["used"][k]), rs((v.get("values_by_growth") or {}).get(k), 0)]
               for k in ("10", "25", "50", "75", "90")]))
    # 4. value
    m = v.get("model")
    b.append(("h2", "4. Value driver"))
    if m:
        b.append(("p", "V = NOPAT × (1 − g ÷ RONIC) ÷ (r − g): growth must be paid for by reinvestment, so it adds value "
                       "only when the return on new capital beats the discount rate. Growth fades in a straight line to "
                       f"{pct(m['terminal_growth'])} by year 10; after that returns fade halfway to the discount rate."))
        rows = [["Earnings base", cr(m["base"]), m["base_note"]],
                ["Return on new capital", pct(m["returns"]), m["returns_note"]],
                ["Discount rate", pct(m["discount_rate"]), f"risk tier: {m['tier']}"]]
        rows += [[k, cr(x), ""] for k, x in m["bridge"]]
        if m.get("justified_pb") is not None:
            rows.append(["Justified price / book (middle)", mult(m["justified_pb"]), f"book value {rs(m['book_per_share'])} / share"])
        b.append(("table", ["Input", "Value", "Source"], rows))
    else:
        b.append(("p", f"Not valued: {r['valuation'].get('reason') or 'no method applies'}."))
    i = v["inputs"]
    b.append(("table", ["Input", "Value"], [
        ["Revenue (TTM)", cr(i["revenue_ttm"])], ["EBIT (TTM)", cr(i["ebit_ttm"])], ["Owners' profit (TTM)", cr(i["ni_ttm"])],
        ["Period", i["ttm_note"]], ["Tax rate", f"{pct(i['tax_rate'])} ({i['tax_note']})"],
        ["ROIC by year", ", ".join(f"{e[:4]} {pct(x)}" for e, x in i["roic_years"]) or "—"],
        ["ROE by year", ", ".join(f"{e[:4]} {pct(x)}" for e, x in i["roe_years"]) or "—"],
        ["Owners' equity / debt / cash", f"{cr(i['equity'])} / {cr(i['debt'])} / {cr(i['cash'])} ({i['bs_date']})"],
        ["Diluted shares", f"{(i['shares'] or 0) / 1e7:,.2f} cr"],
        ["Reinvestment rate / payout", f"{pct(i['reinvestment_rate'])} / {pct(i['payout'])}"]]))
    if i.get("notes"):
        b.append(("list", i["notes"]))
    s = v["screen"]
    b.append(("h2", "Market"))
    b.append(("table", ["Price date", "Market cap", "Traded / day", "P/E (TTM)", "P/B", "Trend"],
              [[p.get("as_of") or "—", "—" if s["mcap_cr"] is None else f"₹{s['mcap_cr']:,.0f} cr",
                "—" if s["adtv_cr"] is None else f"₹{s['adtv_cr']:,.2f} cr", mult(s["pe"]), mult(s["pb"]),
                (r.get("trend") or {}).get("verdict") or "—"]]))
    h = r.get("history") or []
    if h:
        b.append(("h2", "History"))
        b.append(("table", ["FY end", "Revenue", "Net income", "EPS", "Op. margin", "ROE", "D/E", "FCF/NI"],
                  [[y["period_end"], cr(y["revenue"]), cr(y["net_income"]), rs(y["eps"]), pct(y["operating_margin"]),
                    pct(y["roe"]), num(y["debt_to_equity"]), pct(y["fcf_conversion"], 0)] for y in h]))
    b.append(("p", f"_{DISCLAIMER}_"))
    return b
