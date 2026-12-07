"""Report = list of blocks rendered to both Markdown and self-contained HTML."""
from __future__ import annotations

import html
from pathlib import Path

DISCLAIMER = ("Model-generated research for personal use, not investment advice. Figures come from third-party data "
              "that may contain errors; verify key numbers against the company's NSE/BSE filings before acting.")
SIGNAL_COLOR = {"BUY": "#0a7a32", "WATCH": "#2b6cb0", "HOLD": "#8a6d00", "EXPENSIVE": "#c05621", "SELL": "#b00020",
                "AVOID": "#b00020", "NO SIGNAL": "#555", "NOT RATED": "#555"}


# ---------- formatting ----------
def pct(x, d=1):
    return "—" if x is None else f"{x * 100:.{d}f}%"


def num(x, d=2):
    return "—" if x is None else f"{x:,.{d}f}"


def rs(x, d=2):
    return "—" if x is None else f"₹{x:,.{d}f}"


def cr(x):
    """Indian crore (1 cr = 10 million)."""
    return "—" if x is None else f"₹{x / 1e7:,.0f} cr"


def mult(x):
    return "—" if x is None else f"{x:.1f}x"


# ---------- content ----------
def quality_label(q: dict) -> str:
    if q.get("score") is None:
        return "—"
    s = f"{q['passed']}/{q['evaluated']}"
    return s if q["evaluated"] == q["total"] else f"{s} (of {q['total']})"


def build_blocks(r: dict, prev: dict | None = None) -> list[tuple]:
    if r.get("v3"):
        from .render_v3 import build_blocks_v3
        return build_blocks_v3(r, prev)
    if r.get("failed"):
        c = r["company"]
        return [("h1", f"{c['exchange']}:{c['symbol']}"), ("p", f"Run {r['run_at'][:19]} UTC"),
                ("signal", "NO SIGNAL", "UNKNOWN", "n/a"), ("list", r["decision"]["reasons"]),
                ("p", "No analysis was possible. Fix the data source (or add data/manual/<SYMBOL>.json) and re-run."),
                ("p", f"_{DISCLAIMER}_")]
    c, p, d = r["company"], r["price"], r["decision"]
    lv, val = d.get("levels") or {}, r["valuation"]
    b: list[tuple] = [("h1", f"{c['name']} ({c['exchange']}:{c['symbol']})"),
                      ("p", f"Run {r['run_at'][:19]} UTC · model v{r['model_version']} · {c['sector'] or '?'} / {c['industry'] or '?'}")]

    b.append(("signal", d["signal"], d["status"], d["confidence"]))
    b.append(("table", ["Price", "Target (base fair value)", "Buy below", "Sell above", "Bear – Bull range", "Margin of safety", "Upside to target"],
              [[rs(p["price"]), rs(lv.get("target")), rs(lv.get("buy_below")), rs(lv.get("sell_above")),
                f"{rs(lv.get('bear_value'), 0)} – {rs(lv.get('bull_value'), 0)}", pct(lv.get("margin_of_safety")),
                pct(lv.get("upside_to_target"))]]))
    b.append(("list", d["reasons"]))
    if r.get("reverse_dcf_growth") is not None:
        b.append(("p", f"**Reverse DCF:** the current price implies owner earnings growing ~{pct(r['reverse_dcf_growth'])} a year "
                       f"for {r['assumptions']['valuation']['high_growth_years']} years before fading — compare with base-case "
                       f"growth of {pct(val.get('base_growth'))}. Ask whether the business can beat that."))
    if prev:
        b.append(("h2", "Change since last run"))
        b.append(("table", ["", "Previous", "Now"], [
            ["Run", prev["run_at"][:10], r["run_at"][:10]],
            ["Signal", prev["signal"], d["signal"]],
            ["Price", rs(prev["price"]), rs(p["price"])],
            ["Fair value", rs(prev["fair_value"]), rs(lv.get("fair_value"))],
            ["Latest statements", prev["latest_period"], c["latest_period"]]]))

    b.append(("h2", "Data provenance & quality"))
    b.append(("table", ["Item", "Value"], [
        ["Price", f"{rs(p['price'])} · {p['source']} · {p['as_of'][:16]}"],
        ["Statements", f"{c['source']} · basis: {c['basis']} · latest FY end {c['latest_period']}"],
        ["Fetched", c["fetched_at"][:16]]]))
    issues = [f"**{i['level'].upper()}** {i['message']}" for i in r["data_quality"]] + c.get("notes", [])
    b.append(("list", issues or ["No data-quality issues detected."]))

    ps, m = r["per_share"], r["multiples"]
    b.append(("h2", "Balance-sheet value (your formula)"))
    b.append(("p", "(Total assets − Total liabilities) ÷ Shares is **book value per share**: what shareholders put in plus "
                   "retained profit, at accounting cost. It is a floor/reference, not what the business is worth — "
                   "a great business earns far more than its book value, which is why the headline value uses owner earnings."))
    b.append(("table", ["Measure", "Per share", "Price multiple"], [
        ["(TA − TL) ÷ shares (as briefed)", rs(ps.get("bvps_raw_formula")), ""],
        ["Book value/share (less minority & preference)", rs(ps.get("bvps")), mult(m.get("pb"))],
        ["Tangible book value/share", rs(ps.get("tangible_bvps")), ""],
        ["Net current asset value/share (Graham net-net)", rs(ps.get("ncav_per_share")), ""]]))

    b.append(("h2", "Valuation"))
    if val.get("available"):
        b.append(("list", val["notes"]))
        if val["method"] == "owner_earnings_dcf":
            b.append(("p", f"Two-stage owner-earnings DCF (equity basis). Normalized owner earnings/share "
                           f"{rs(val['normalized_oe_per_share'])} (avg of last {r['owner_earnings']['normalize_years']} yrs)."))
            rows = [[k.title(), rs(cs["oe0"]), pct(cs["g"]), pct(cs["r"]), pct(cs["g_term"]), pct(cs["terminal_share"], 0),
                     rs(cs["value"])] for k, cs in val["cases"].items()]
            b.append(("table", ["Case", "Start OE/share", "Stage-1 growth", "Discount rate", "Terminal growth",
                                "Terminal share", "Value/share"], rows))
            if val.get("growth_ladder"):
                price = (r.get("price") or {}).get("price")
                vs = lambda x: "—" if not (x and price) else (f"{price / x - 1:.0%} above" if price > x else f"{1 - price / x:.0%} below")
                b.append(("p", "Fair value at fixed growth rates (growth held forever, same discount rate). A BUY also needs "
                               f"the price below the value at conservative growth ({pct(val['conservative']['growth'])}: "
                               f"{rs(val['conservative']['value'])}) and below the bear case."))
                b.append(("table", ["Growth assumed", "Fair value / share", "Price vs fair value"],
                          [[pct(float(g)), rs(x), vs(x)] for g, x in val["growth_ladder"].items()]))
            if val.get("sensitivity"):
                gs = list(val["sensitivity"][0]["values"].keys())
                b.append(("p", "Sensitivity of base value — rows: discount rate, columns: stage-1 growth"))
                b.append(("table", ["r \\ g"] + [pct(float(g)) for g in gs],
                          [[pct(row["r"])] + [rs(row["values"][g], 0) for g in gs] for row in val["sensitivity"]]))
        elif val["method"] == "earnings_power_provisional":
            rows = [[k.title(), rs(cs["oe0"]), pct(cs["g"]), pct(cs["r"]), rs(cs["value"])] for k, cs in val["cases"].items()]
            b.append(("table", ["Case", "Owner earnings/share", "Growth forever", "Discount rate", "Value/share"], rows))
        else:
            rows = [[k.title(), pct(cs["roe"]), pct(cs["r"]), pct(cs["g"]), mult(cs["justified_pb"]), rs(cs["value"])]
                    for k, cs in val["cases"].items()]
            b.append(("table", ["Case", "ROE", "Cost of equity", "Growth", "Justified P/B", "Value/share"], rows))
    else:
        b.append(("p", f"No intrinsic value: {val.get('reason')}"))
    x = r["cross_checks"]
    b.append(("table", ["Cross-check", "Value/share", "Meaning"], [
        ["Earnings-power value", rs(x["earnings_power_value"]), "No growth at all: owner earnings ÷ r"],
        ["Graham number", rs(x["graham_number"]), "√(22.5 × EPS × BVPS): Graham's defensive ceiling"],
        ["Tangible book value / diluted share", rs(x["book_value"]),
         "Owners' equity minus goodwill and intangibles, per share after dilution (options, convertibles)"]]))
    b.append(("table", ["P/E", "P/B", "Earnings yield", "Owner-earnings yield", "FCF yield"],
              [[mult(m.get("pe")), mult(m.get("pb")), pct(m.get("earnings_yield")), pct(m.get("owner_earnings_yield")),
                pct(m.get("fcf_yield"))]]))

    oe = r.get("owner_earnings")
    if oe:
        b.append(("h2", "Owner earnings (Buffett 1986)"))
        b.append(("p", f"OE = Net income − One-offs + D&A + ΔWorking capital − Maintenance capex. Maintenance capex estimated "
                       f"(Greenwald): growth capex = PP&E/Sales ({pct(oe['ppe_to_sales'])}) × revenue increase. Estimates, not reported facts."))
        b.append(("table", ["FY end", "Net income", "One-offs", "D&A", "ΔWC", "Total capex", "Maint. capex", "Owner earnings", "OE/share", "Estimated"],
                  [[o["period_end"], cr(o["net_income"]), cr(o["unusual_items"]), cr(o["depreciation"]), cr(o["change_in_wc"]), cr(o["total_capex"]),
                    cr(o["maintenance_capex"]), cr(o["owner_earnings"]), rs(o["oe_per_share"]),
                    ", ".join(o.get("imputed", [])) or "—"] for o in oe["rows"]]))
        if oe["warnings"]:
            b.append(("list", oe["warnings"]))

    q = r["quality"]
    if q.get("skipped"):
        b.append(("h2", "Business quality — not assessed"))
        b.append(("p", f"Skipped: {q['skipped']}."))
    else:
        b.append(("h2", f"Business quality — {quality_label(q)} judged checks passed ({pct(q['score'], 0)})"))
    def fmt_check(c):
        v = c["value"]
        if v is None:
            return "—"
        return mult(v) if "coverage" in c["name"].lower() else (num(v) if "equity" in c["name"].lower() or "CV" in c["name"] else pct(v))
    b.append(("table", ["Check", "Value", "Rule", "Result"],
              [[c["name"], fmt_check(c), c["rule"],
                ("N/A (missing data)" if c["passed"] is None else "PASS" if c["passed"] else
                 ("FAIL (critical)" if c["critical"] else "FAIL"))] for c in q["checks"]]))
    if r.get("piotroski"):
        pf = r["piotroski"]
        b.append(("p", f"**Piotroski F-score: {pf['score']}/{pf['evaluated']} evaluable** (of 9; ≥7 strong, ≤3 weak) — " +
                  "; ".join(f"{k} {'?' if v is None else '✓' if v else '✗'}" for k, v in pf["tests"].items())))

    b.append(("h2", "Five-year history"))
    h = r["history"]
    b.append(("table", ["FY end", "Revenue", "Net income", "EPS", "BVPS", "Op. margin", "ROE", "ROCE", "D/E", "FCF", "FCF/NI"],
              [[y["period_end"], cr(y["revenue"]), cr(y["net_income"]), rs(y["eps"]), rs(y["bvps"]), pct(y["operating_margin"]),
                pct(y["roe"]), pct(y["roce"]), num(y["debt_to_equity"]), cr(y["fcf"]), pct(y["fcf_conversion"], 0)] for y in h]))
    g = r["growth"]
    b.append(("table", ["Revenue CAGR", "EPS CAGR", "BVPS CAGR", "Share count CAGR", "Sustainable growth (ROE×retention)"],
              [[pct(g.get("revenue_cagr")), pct(g.get("eps_cagr")), pct(g.get("bvps_cagr")), pct(g.get("share_count_cagr"), 2),
                pct(g.get("sustainable_growth"))]]))

    a = r["assumptions"]
    b.append(("h2", "Assumptions used"))
    b.append(("list", [f"**{sec}**: " + ", ".join(f"{k}={v}" for k, v in vals.items())
                       for sec, vals in a.items() if isinstance(vals, dict)]))
    b.append(("p", f"_{DISCLAIMER}_"))
    return b


# ---------- renderers ----------
def render_markdown(blocks) -> str:
    out = []
    for blk in blocks:
        kind = blk[0]
        if kind == "h1":
            out.append(f"# {blk[1]}\n")
        elif kind == "h2":
            out.append(f"\n## {blk[1]}\n")
        elif kind == "p":
            out.append(blk[1] + "\n")
        elif kind == "signal":
            out.append(f"## Signal: **{blk[1]}** · {blk[2]} · confidence {blk[3]}\n")
        elif kind == "list":
            out.extend(f"- {i}" for i in blk[1])
            out.append("")
        elif kind == "table":
            hdr, rows = blk[1], blk[2]
            out.append("| " + " | ".join(hdr) + " |")
            out.append("|" + "---|" * len(hdr))
            out.extend("| " + " | ".join(str(c) for c in row) + " |" for row in rows)
            out.append("")
    return "\n".join(out)


def _inline(s: str) -> str:
    s = html.escape(s)
    parts = s.split("**")
    s = "".join(f"<b>{p}</b>" if i % 2 else p for i, p in enumerate(parts))
    if s.startswith("_") and s.endswith("_"):
        s = f"<i>{s[1:-1]}</i>"
    return s


CSS = """body{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#1a1a1a}
h1{font-size:22px;margin-bottom:4px}h2{font-size:17px;margin-top:28px;border-bottom:1px solid #ddd;padding-bottom:4px}
table{border-collapse:collapse;margin:8px 0;font-size:13px}td,th{border:1px solid #ddd;padding:4px 8px;text-align:right}
th{background:#f5f5f5}td:first-child,th:first-child{text-align:left}.sig{display:inline-block;padding:6px 14px;border-radius:6px;
color:#fff;font-weight:700;font-size:18px;margin-right:10px}.meta{color:#555}"""


def render_html(blocks, title="Report") -> str:
    out = [f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title><style>{CSS}</style></head><body>"]
    for blk in blocks:
        kind = blk[0]
        if kind == "h1":
            out.append(f"<h1>{html.escape(blk[1])}</h1>")
        elif kind == "h2":
            out.append(f"<h2>{html.escape(blk[1])}</h2>")
        elif kind == "p":
            out.append(f"<p>{_inline(blk[1])}</p>")
        elif kind == "signal":
            out.append(f"<p><span class='sig' style='background:{SIGNAL_COLOR.get(blk[1].split(':')[0], '#555')}'>{blk[1]}</span>"
                       f"<span class='meta'>{blk[2]} · confidence {blk[3]}</span></p>")
        elif kind == "list":
            out.append("<ul>" + "".join(f"<li>{_inline(i)}</li>" for i in blk[1]) + "</ul>")
        elif kind == "table":
            out.append("<table><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in blk[1]) + "</tr>" +
                       "".join("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in row) + "</tr>" for row in blk[2]) +
                       "</table>")
    out.append("</body></html>")
    return "\n".join(out)


def write_report(result: dict, out_dir: Path, prev: dict | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    blocks = build_blocks(result, prev)
    sym = result["company"]["symbol"]
    (out_dir / f"{sym}.md").write_text(render_markdown(blocks))
    path = out_dir / f"{sym}.html"
    path.write_text(render_html(blocks, f"{sym} — {result['decision']['signal']}"))
    return path


ORDER = {"BUY": 0, "WATCH": 1, "HOLD": 2, "EXPENSIVE": 3, "AVOID": 4, "SELL": 4, "NOT RATED": 5, "NO SIGNAL": 6}
SUMMARY_HEADERS = ["Symbol", "Rating", "Valuation", "Price", "Fair value", "Buy below", "Sell above", "MoS",
                   "Quality", "Confidence", "Years", "Why"]


def rating_label(r: dict) -> str:
    d = r["decision"]
    if d["signal"] == "NOT RATED":
        return f"NOT RATED: {d['status']}"
    return d["signal"] + (" (prov.)" if d.get("provisional") else "")


def why(r: dict, width: int | None = None) -> str:
    reasons = [x for x in r["decision"]["reasons"] if not x.startswith("PROVISIONAL")] or r["decision"]["reasons"]
    s = (reasons[0] if reasons else "").replace("Data quality: ", "")
    return s if width is None or len(s) <= width else s[: width - 1] + "…"


def sort_results(results: list[dict]) -> list[dict]:
    return sorted(results, key=lambda r: (ORDER.get(r["decision"]["signal"], 9), bool(r["decision"].get("provisional")),
                                          -((r["decision"].get("levels") or {}).get("margin_of_safety") or -9),
                                          r["company"]["symbol"]))


def summary_row(r: dict, why_width: int | None = None) -> list[str]:
    lv = r["decision"].get("levels") or {}
    return [r["company"]["symbol"], rating_label(r), r["decision"]["status"], rs(r["price"]["price"]),
            rs(lv.get("fair_value")), rs(lv.get("buy_below")), rs(lv.get("sell_above")), pct(lv.get("margin_of_safety")),
            quality_label(r["quality"]), r["decision"]["confidence"], str(len(r.get("history") or [])), why(r, why_width)]


def render_summary(results: list[dict], out_dir: Path) -> Path:
    rows = [summary_row(r) for r in sort_results(results)]
    counts = {}
    for r in results:
        counts[rating_label(r)] = counts.get(rating_label(r), 0) + 1
    blocks = [("h1", f"Ratings summary — {results[0]['run_at'][:10]}" if results else "Ratings summary"),
              ("p", " · ".join(f"**{k}**: {v}" for k, v in sorted(counts.items(), key=lambda kv: ORDER.get(kv[0].split(" ")[0], 9)))),
              ("table", SUMMARY_HEADERS, rows),
              ("p", "MoS = margin of safety: how far the price is below (+) or above (−) fair value. "
                    "(prov.) = provisional rating from fewer than 3 years of statements (no-growth value)."),
              ("p", f"_{DISCLAIMER}_")]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "SUMMARY.md").write_text(render_markdown(blocks))
    path = out_dir / "SUMMARY.html"
    path.write_text(render_html(blocks, "Watchlist summary"))
    return path
