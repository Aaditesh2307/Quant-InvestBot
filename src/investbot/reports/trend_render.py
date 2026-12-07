"""Trend reports: one summary for every company (HTML + Markdown + CSV for spreadsheets) and per-company detail."""
from __future__ import annotations

import csv
from pathlib import Path

from ..analysis.trends import Trend
from .render import DISCLAIMER, cr, num, pct, render_html, render_markdown

ORDER = {"IMPROVING": 0, "IMPROVING (mixed)": 1, "STABLE": 2, "MIXED": 3, "DETERIORATING": 4, "INSUFFICIENT DATA": 5,
         "EXCLUDED": 6}
STATUS = {"OK": 0, "NEEDS REVIEW": 1, "SMALL / ILLIQUID": 2, "EXCLUDED": 3, "NOT TRADED": 4}
SUMMARY_HEADERS = ["Symbol", "Company", "Status", "Trend", "Score", "Latest", "Revenue", "Rev Δ", "Net profit", "Core profit Δ",
                   "Margin", "Margin Δ", "Compared with", "Liab/Assets", "Debt/Eq", "Assets Δ", "Liab Δ", "OCF/Profit",
                   "F-score", "Price", "Mkt cap (cr)", "Traded/day (cr)", "P/E (TTM)", "P/B", "P/Tangible BV",
                   "EV/EBIT", "Sector", "P/E vs sector", "EV/EBIT vs sector", "Earnings to", "Flags", "Why not ranked", "Formerly", "Key signals"]


def pp(x):
    return "—" if x is None else f"{x * 100:+.1f} pp"


def sort(trends: list[Trend]) -> list[Trend]:
    st = lambda t: STATUS.get(getattr(getattr(t, "screen", None), "status", "OK"), 9)
    return sorted(trends, key=lambda t: (st(t), ORDER.get(t.verdict, 9), -t.score, t.symbol))


def _x(v, d=1):
    return "—" if v is None else f"{v:,.{d}f}"


def _rel(x):
    """(ratio, median, n) -> '1.8x median 32.1 (n=14)'"""
    return "—" if not x else f"{x[0]:.1f}× median {x[1]:.1f} (n={x[2]})"


def _ratio(r):
    if r is None:
        return "—"
    return ">500%" if r > 5 else "<−500%" if r < -5 else f"{r:.0%}"


def _short_against(t: Trend) -> str:
    a = t.compare.get("against", "")
    return ("YoY" if a.startswith("the same quarter") else "earlier qtrs avg" if a.startswith("the average")
            else "prev qtr" if a.startswith("the previous") else "—")


def summary_row(t: Trend, width: int | None = 90) -> list[str]:
    q, c = t.latest, t.compare
    s0 = next((s for s in t.snapshots if s.assets is not None), None)
    key = "; ".join(txt for sc, txt in sorted(t.signals, key=lambda x: (-abs(x[0]), -x[0])) if sc != 0) or \
        "; ".join(txt for _, txt in t.signals)
    if width and len(key) > width:
        key = key[: width - 1] + "…"
    from ..analysis.trends import _margin
    sc = getattr(t, "screen", None)
    g = lambda k: getattr(sc, k, None) if sc else None
    flags = "; ".join(x for _, x in t.flags)
    return [t.symbol, t.name[:28], g("status") or "—", t.verdict, f"{t.score:+.1f}", q.label if q else "—",
            cr(q.revenue) if q else "—", pct(c.get("revenue"), 0), cr(q.net_income) if q else "—", pct(c.get("profit"), 0),
            pct(_margin(t, q)) if q else "—", pp(c.get("margin_change")),
            _short_against(t), pct(s0.liab_to_assets, 0) if s0 else "—", num(s0.debt_to_equity) if s0 else "—",
            pct(c.get("assets"), 0), pct(c.get("liabilities"), 0), _ratio(t.ocf_ratio),
            f"{g('fscore')}/{g('fscore_n')}" if g("fscore") is not None else "—",
            _x(g("price"), 2), _x(g("mcap") / 1e7 if g("mcap") else None, 0), _x(g("adtv") / 1e7 if g("adtv") is not None else None, 2),
            _x(g("pe")), _x(g("pb")), _x(g("ptb")), _x(g("ev_ebit")), g("sector") or "—",
            _rel((g("vs_sector") or {}).get("pe")), _rel((g("vs_sector") or {}).get("ev_ebit")), g("ttm_end") or "—",
            flags if not width else (flags[:width] + ("…" if len(flags) > width else "")),
            " | ".join(g("reasons") or []), ", ".join(t.formerly), key]


def write_summary(trends: list[Trend], out_dir: Path, source_note: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = sort(trends)
    counts = {}
    for t in ts:
        counts[t.verdict] = counts.get(t.verdict, 0) + 1
    blocks = [("h1", f"How companies are moving — {len(ts)} companies"),
              ("p", " · ".join(f"**{k}**: {v}" for k, v in sorted(counts.items(), key=lambda kv: ORDER.get(kv[0], 9)))),
              ("p", source_note),
              ("table", SUMMARY_HEADERS, [summary_row(t) for t in ts]),
              ("p", "Status: OK = tradable, big and liquid enough, nothing to review; NEEDS REVIEW = a >500% move or a "
                    "likely acquisition makes the comparison unreliable; SMALL / ILLIQUID = market cap or daily traded value "
                    "below the minimum; EXCLUDED = negative or near-zero revenue; NOT TRADED = merged, delisted or suspended. "
                    "Prices are today's; P/E and EV/EBIT use the last four reported quarters (see 'Earnings to')."),
              ("p", "Rev Δ / Core profit Δ (pre-tax profit before one-off items): latest quarter vs the comparison shown (YoY = same quarter last year; "
                    "'earlier qtrs avg' = average of the earlier quarters of the same financial year, which does not "
                    "remove seasonality). Margin = operating margin (before other income, exceptional items, interest, "
                    "tax) where filed, else net margin. Liab/Assets, Debt/Eq: latest balance sheet in the data. "
                    "Assets Δ / Liab Δ need two balance-sheet dates (each within ~2 quarters of the latest results). "
                    "Score (weighted): core profit ±2, cash conversion ±1.5, revenue / margin / assets-vs-liabilities ±1, "
                    "annual revenue / equity / debt ±0.5; −3 red flag (loss swing, negative equity). Lenders: pre-tax margin."),
              ("p", f"_{DISCLAIMER}_")]
    (out_dir / "TRENDS.md").write_text(render_markdown(blocks))
    path = out_dir / "TRENDS.html"
    path.write_text(render_html(blocks, "Trends"))
    with open(out_dir / "trends.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(SUMMARY_HEADERS)
        for t in ts:
            w.writerow(summary_row(t, width=None))
    return path


def detail_blocks(t: Trend) -> list[tuple]:
    b = [("h1", f"{t.name} ({t.symbol}) — {t.verdict}"),
         ("p", f"{t.basis} · format {t.fmt}{' · lender' if t.lender else ''} · score {t.score:+.1f}"
               + (f" · latest quarter compared with {t.compare['against']}" if t.compare.get("against") else ""))]
    sc = getattr(t, "screen", None)
    if sc:
        b.append(("p", f"Status: **{sc.status}**" + (" — " + " | ".join(sc.reasons) if sc.reasons else "")))
    if t.flags:
        b.append(("list", ["⚑ " + x for _, x in t.flags]))
    if t.signals:
        b.append(("list", [("▲ " if s > 0 else "▼ " if s < 0 else "• ") + f"{txt}  ({s:+.1f})" for s, txt in t.signals]))
    rows = [[p.label, f"{p.start} → {p.end}", cr(p.revenue), cr(p.op_profit), cr(p.core), cr(p.exceptional),
             cr(p.net_income), pct(p.op_margin), pct(p.margin), num(p.eps)] for p in t.periods]
    if rows:
        b += [("h2", "Profit & loss by period"),
              ("table", ["Period", "Dates", "Revenue", "Operating profit", "Core profit (pre-tax)", "One-offs",
                         "Net profit (owners)", "Op. margin", "Net margin", "EPS"], rows)]
    snaps = [s for s in t.snapshots if s.assets is not None]
    if snaps:
        b += [("h2", "Balance sheet by date"),
              ("table", ["Date", "Assets", "Liabilities", "Owners' equity", "Debt", "Cash & inv.", "Liab/Assets",
                         "Debt/Equity", "Current ratio"],
               [[s.date, cr(s.assets), cr(s.liabilities), cr(s.equity), cr(s.debt), cr(s.cash), pct(s.liab_to_assets, 0),
                 num(s.debt_to_equity), num(s.current_ratio)] for s in snaps])]
    else:
        b.append(("p", "No balance sheet in the loaded filings. Balance sheets come with half-year (Sep) and annual "
                       "(Mar) results; quarterly (Jun/Dec) filings carry only the P&L."))
    if len(snaps) < 2:
        b.append(("p", "Asset/liability direction needs at least two balance-sheet dates: import another period's CSV."))
    return b


def write_detail(t: Trend, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    blocks = detail_blocks(t) + [("p", f"_{DISCLAIMER}_")]
    (out_dir / f"{t.symbol}.trend.md").write_text(render_markdown(blocks))
    path = out_dir / f"{t.symbol}.trend.html"
    path.write_text(render_html(blocks, f"{t.symbol} trend"))
    return path
