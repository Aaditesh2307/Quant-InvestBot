"""PDF of the IMPROVING and DETERIORATING companies, from the latest trends.csv (written by `investbot trends`).

Rendered as print-ready HTML, then printed to PDF by headless Chrome (no extra Python dependency)."""
from __future__ import annotations

import csv
import html
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

CHROME = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "google-chrome", "chromium", "chromium-browser"]


def latest_trends_csv(reports: Path) -> Path:
    found = sorted(reports.glob("*/trends.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not found:
        raise FileNotFoundError("No trends.csv yet: run `investbot trends` first")
    return found[0]


def _num(s: str) -> float | None:
    m = re.search(r"[-+]?\d[\d,]*\.?\d*", s or "")
    return float(m.group().replace(",", "")) if m else None


def _cls(s: str) -> str:
    v = _num(s)
    return "" if v is None else ("up" if v > 0 else "dn" if v < 0 else "")


def _signals(text: str, n: int = 2) -> str:
    parts = [p.strip() for p in (text or "").split(";") if p.strip()]
    # the table already shows revenue / core profit / margin: keep the balance-sheet and other signals
    keep = [p for p in parts if not re.match(r"(Revenue|Core profit|Operating margin|Net profit)\b", p)] or parts
    out = []
    for p in keep[:n]:
        p = re.sub(r" \(\d{4}-\d\d-\d\d → \d{4}-\d\d-\d\d\)", "", p).replace(" vs YoY", " YoY")
        out.append(html.escape(p))
    return "<br>".join(out)


def _sign(s: str) -> str:
    v = _num(s)
    return s if (v is None or s.startswith(("+", "-", "−")) or v == 0) else "+" + s


_WARN = ""


def _table(rows: list[dict], title: str, note: str, cls: str) -> str:
    body = "".join(f"""<tr>
      <td class="r">{i}</td><td><b>{html.escape(r['Symbol'])}</b><div class="nm">{html.escape(r['Company'][:44])}</div></td>
      <td class="r"><span class="sc {cls}">{html.escape(r['Score'])}</span></td>
      <td class="r">{html.escape(r['Revenue'])}</td>
      <td class="r {_cls(r['Rev Δ'])}">{html.escape(_sign(r['Rev Δ']))}</td>
      <td class="r {_cls(r['Core profit Δ'])}">{html.escape(_sign(r['Core profit Δ']))}</td>
      <td class="r">{html.escape(r['Margin'])}<div class="sm {_cls(r['Margin Δ'])}">{html.escape(r['Margin Δ'])}</div></td>
      <td class="r">{html.escape(r.get('OCF/Profit', '—'))}</td><td class="r">{html.escape(r.get('F-score', '—'))}</td>
      <td class="r">{html.escape(r.get('P/E (TTM)', '—'))}<div class="sm">{html.escape(r.get('Mkt cap (cr)', '—'))} cr</div></td>
      <td class="r">{html.escape(r['Debt/Eq'])}</td>
      <td class="r {_cls(r['Assets Δ'])}">{html.escape(_sign(r['Assets Δ']))}</td>
      <td class="r {'dn' if (_num(r['Liab Δ']) or 0) > 0 else 'up' if (_num(r['Liab Δ']) or 0) < 0 else ''}">{html.escape(_sign(r['Liab Δ']))}</td>
      <td class="sig">{_signals(r['Key signals'])}{('<div class="fl">⚑ ' + html.escape(r['Flags'][:140]) + '</div>') if r.get('Flags') else ''}</td></tr>""" for i, r in enumerate(rows, 1))
    return f"""<section>{_WARN}<h2 class="{cls}">{title} <span>({len(rows):,} companies)</span></h2><p class="note">{note}</p>
    <table><thead><tr><th class="r">#</th><th>Company</th><th class="r">Score</th><th class="r">Qtr revenue</th>
    <th class="r">Revenue YoY</th><th class="r">Core profit YoY</th><th class="r">Margin</th><th class="r">Cash / profit</th><th class="r">F-score</th><th class="r">P/E · mcap</th>
    <th class="r">Debt / equity</th><th class="r">Assets Δ</th><th class="r">Liabilities Δ</th><th>Other signals</th></tr></thead>
    <tbody>{body}</tbody></table></section>"""


def _excluded(rows: list[dict]) -> str:
    body = "".join(f"<tr><td><b>{html.escape(r['Symbol'])}</b><div class='nm'>{html.escape(r['Company'][:40])}</div></td>"
                   f"<td>{html.escape(r['Status'])}</td><td>{html.escape(r['Trend'])}</td>"
                   f"<td class='sig'>{html.escape(r.get('Why not ranked', ''))}</td></tr>" for r in rows)
    return f"""<section><h2>Not ranked <span>({len(rows):,} companies)</span></h2><p class="note">Improving or deteriorating
    on paper, but left out of the lists above: merged / delisted, too small or illiquid to trade, negative or near-zero revenue, or a
    comparison that needs checking first (a move above ±500%, a likely acquisition).</p>
    <table><thead><tr><th>Company</th><th>Status</th><th>Trend</th><th>Why not ranked</th></tr></thead><tbody>{body}</tbody></table></section>"""


def build_html(csv_path: Path, meta: dict | None = None) -> str:
    meta = meta or {}
    every = list(csv.DictReader(open(csv_path, encoding="utf-8")))
    rows = [r for r in every if r.get("Status", "OK") == "OK"]
    left_out = [r for r in every if r.get("Status", "OK") != "OK" and r["Trend"] in ("IMPROVING", "DETERIORATING")]
    stale = meta.get("stale")
    warn = (f"""<div class="stale">STALE DATA: latest results are for the quarter ended {html.escape(str(meta.get('latest')))};
    results up to {html.escape(str(meta.get('due')))} are already due ({html.escape(str(meta.get('quarters_behind')))} quarter(s)
    behind). This describes the businesses as they were then; prices and multiples are today's. Do not act on it without newer
    results.</div>""" if stale else "")
    global _WARN
    _WARN = '<div class="stale">STALE DATA: see the warning on page 1</div>' if stale else ""
    by = {}
    for r in rows:
        by.setdefault(r["Trend"], []).append(r)
    key = lambda r: (-(_num(r["Score"]) or 0), -(_num(r["Core profit Δ"]) or -1e9))
    imp = sorted(by.get("IMPROVING", []), key=key)
    det = sorted(by.get("DETERIORATING", []), key=lambda r: ((_num(r["Score"]) or 0), (_num(r["Core profit Δ"]) or 1e9)))
    latest = max((r["Latest"] for r in rows if r["Latest"]), key=lambda s: sum(1 for x in rows if x["Latest"] == s), default="")
    cmp_ = {}
    for r in rows:
        cmp_[r["Compared with"]] = cmp_.get(r["Compared with"], 0) + 1
    counts = " · ".join(f"{k.lower()} <b>{len(v):,}</b>" for k, v in sorted(by.items(), key=lambda kv: -len(kv[1])))
    top = lambda lst, n=10: "".join(f"<li><b>{html.escape(r['Symbol'])}</b> {html.escape(r['Company'][:34])} "
                                    f"<span class='mu'>score {html.escape(r['Score'])} · revenue {html.escape(_sign(r['Rev Δ']))} · core profit {html.escape(_sign(r['Core profit Δ']))}</span></li>" for r in lst[:n])
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Improving and deteriorating companies</title><style>
@page{{size:A4 landscape;margin:12mm 10mm 14mm}}
body{{font:8.4px/1.35 -apple-system,"Helvetica Neue",Arial,sans-serif;color:#14171c;margin:0}}
h1{{font-size:20px;margin:0 0 2px}}h2{{font-size:14px;margin:0 0 3px;break-after:avoid}}h2 span{{font-weight:400;color:#5d6673;font-size:11px}}
h2.g{{color:#13795b}}h2.r{{color:#b42318}}.sub{{color:#5d6673;font-size:10px;margin-bottom:10px}}
.cover{{display:grid;grid-template-columns:1fr 1fr;gap:10px 18px;margin-bottom:8px}}
.box{{border:1px solid #e3e6ea;border-radius:6px;padding:8px 10px;font-size:9.4px}}.box h3{{margin:0 0 4px;font-size:10.5px}}
.box ol{{margin:0;padding-left:16px}}.box li{{margin:1px 0}}.mu{{color:#5d6673}}
section{{break-before:page}}.note{{color:#5d6673;margin:0 0 5px;font-size:9px}}
table{{width:100%;border-collapse:collapse}}thead{{display:table-header-group}}tr{{break-inside:avoid}}
th{{text-align:left;font-size:7.6px;text-transform:uppercase;letter-spacing:.03em;color:#5d6673;border-bottom:1.2px solid #c9ced6;padding:3px 4px;background:#f6f7f9}}
td{{padding:2.6px 4px;border-bottom:.5px solid #e3e6ea;vertical-align:top}}tbody tr:nth-child(even) td{{background:#fbfbfc}}
.r{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}.nm{{color:#5d6673;font-size:7.6px}}.sm{{font-size:7.4px}}
.sig{{color:#3b4350;font-size:7.6px;max-width:250px}}.up{{color:#13795b}}.dn{{color:#b42318}}
.fl{{color:#9a5b00;margin-top:1px}}.stale{{position:running(st);background:#fdeceb;border:1.5px solid #b42318;color:#7a271a;font-weight:700;padding:5px 8px;border-radius:5px;margin:0 0 6px;font-size:9.5px}}
section .stale{{margin-bottom:4px}}
.sc{{display:inline-block;min-width:18px;text-align:center;border-radius:8px;padding:0 4px;font-weight:700}}.sc.g{{background:#e3f4ec;color:#13795b}}.sc.r{{background:#fdeceb;color:#b42318}}
</style></head><body>
{warn}<h1>Improving and deteriorating NSE companies</h1>
<div class="sub">Latest quarter: <b>{html.escape(latest)}</b> · source: NSE XBRL filings (official) · generated {datetime.now():%d %b %Y %H:%M} from {html.escape(csv_path.name)}</div>
<div class="cover">
 <div class="box"><h3>{len(rows):,} tradable companies (of {len(every):,})</h3>{counts}<br>
 <span class="mu">Only companies that traded in the last 30 days with market cap ≥ ₹500 cr and ≥ ₹1 cr traded a day, positive
 revenue, and no comparison needing review. {len(left_out):,} improving/deteriorating companies left out are listed at the end.</span><br><br>
 <b>How a company is judged.</b> Latest quarter vs the same quarter last year ({cmp_.get('YoY', 0):,} companies; others vs the earlier
 quarters of the same year or the previous quarter). Weighted score: core profit ±2, cash conversion ±1.5,
 revenue, margin and assets-vs-liabilities ±1, smaller balance-sheet moves ±0.5, −3 for red flags (swing to loss, negative equity).
 <i>Core profit</i> = pre-tax profit before one-off items; lenders are judged on pre-tax margin. Small bases (year-ago value under
 ₹1 cr or under 20% of today's) are not turned into percentages. Weights are judgement, not yet backtested.<br>
 <b>IMPROVING</b> = clearly positive score with no red flags · <b>DETERIORATING</b> = clearly negative score or a red flag.</div>
 <div class="box"><h3>Reading the tables</h3>
 <b>Revenue / core profit YoY</b>: change vs the same quarter a year earlier. <b>Margin</b>: operating margin (pre-tax for lenders), with the change in
 percentage points. <b>Cash / profit</b>: operating cash flow ÷ profit, latest half-year or year. <b>F-score</b>: Piotroski (last two
 annual statements). <b>P/E</b>: today's price ÷ the last four reported quarters' profit. <b>Liab / assets</b>, <b>debt / equity</b>: latest balance sheet. <b>Assets Δ / liabilities Δ</b>: change between the last
 two balance-sheet dates (green liabilities Δ = falling). Large percentages on small bases (e.g. profit rising from near zero) are
 real but fragile: check the size of the numbers.<br><br>
 <b>Not a buy/sell list.</b> Trend says how the business is moving, not whether the share price is cheap. Data ends at the
 period shown above.</div>
 <div class="box"><h3 style="color:#13795b">Top 10 improving</h3><ol>{top(imp)}</ol></div>
 <div class="box"><h3 style="color:#b42318">Top 10 deteriorating</h3><ol>{top(det)}</ol></div>
</div>
{_table(imp, "Improving", "Sorted by trend score, then core-profit growth.", "g")}
{_table(det, "Deteriorating", "Sorted by trend score (worst first), then core-profit change.", "r")}
{_excluded(sorted(left_out, key=lambda r: (r['Status'], r['Symbol'])))}
<p class="note" style="margin-top:8px">Model-generated research for personal use, not investment advice.</p>
</body></html>"""


def write_pdf(csv_path: Path, out_pdf: Path, meta: dict | None = None) -> Path:
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    page = out_pdf.with_suffix(".html")
    page.write_text(build_html(csv_path, meta), encoding="utf-8")
    chrome = next((c for c in CHROME if Path(c).exists() or shutil.which(c)), None)
    if not chrome:
        raise RuntimeError(f"Chrome/Chromium not found; open {page} and print it to PDF")
    subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--no-pdf-header-footer",
                    f"--print-to-pdf={out_pdf}", page.resolve().as_uri()],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    return out_pdf
