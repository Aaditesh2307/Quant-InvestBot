"""One self-contained interactive dashboard (reports/dashboard.html) for EVERY company in the database:
trend (how the business is moving) + valuation rating (undervalued / overvalued, BUY/HOLD/SELL) + filters.

Rebuilt from the database each time: after every import, rating run and trends run (and periodically while an
import is running), so it always covers whatever has been loaded, with nothing hard-coded."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

from ..analysis.trends import build
from ..config import PROJECT_ROOT, load_settings
from ..nse import series
from ..nse import store as nse_store

DEFAULT_PATH = PROJECT_ROOT / "reports" / "dashboard.html"


def _c(x):  # rupees -> crore, rounded
    return None if x is None else round(x / 1e7, 2)


def _r(x, n=4):
    return None if x is None else round(x, n)


def collect(db_path: Path) -> dict:
    conn = sqlite3.connect(db_path)
    nse_store.init(conn)
    conn.row_factory = sqlite3.Row
    max_age = load_settings()["data"]["max_statement_age_days"]
    status = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM nse_filings GROUP BY 1")}
    periods = [dict(period_ended=r[0], relating_to=r[1], companies=r[2]) for r in conn.execute(
        "SELECT period_ended, relating_to, COUNT(DISTINCT symbol) FROM nse_filings WHERE status='ok' "
        "GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC")]
    runs = {}
    try:
        for r in conn.execute(
                "SELECT r.* , json_extract(r.payload,'$.decision.reasons') AS reasons, "
                "json_extract(r.payload,'$.decision.provisional') AS prov, "
                "json_extract(r.payload,'$.decision.expensive') AS exp, "
                "json_extract(r.payload,'$.company.source') AS src, "
                "json_extract(r.payload,'$.company.name') AS cname, "
                "json_extract(r.payload,'$.risk.tier') AS tier, json_extract(r.payload,'$.risk.discount_rate') AS rate, "
                "json_extract(r.payload,'$.reverse_dcf_growth') AS impl, "
                "json_extract(r.payload,'$.valuation.base_growth') AS bg, "
                "json_extract(r.payload,'$.quality.checks') AS qc, json_extract(r.payload,'$.piotroski.score') AS pf, "
                "json_extract(r.payload,'$.piotroski.evaluated') AS pfn, "
                "json_extract(r.payload,'$.v3.rule') AS rule, json_extract(r.payload,'$.v3.rule_text') AS rtext, "
                "json_extract(r.payload,'$.v3.type') AS btype, json_extract(r.payload,'$.v3.dq.score') AS dqs, "
                "json_extract(r.payload,'$.v3.dq.failures') AS dqf, json_extract(r.payload,'$.v3.values') AS vals, "
                "json_extract(r.payload,'$.v3.implied_percentile') AS ipct, json_extract(r.payload,'$.v3.plain_line') AS line, "
                "json_extract(r.payload,'$.v3.red_flags') AS flags3 FROM runs r JOIN "
                "(SELECT symbol s, MAX(id) mid FROM runs WHERE exchange='NSE' "
                "AND coalesce(json_extract(payload,'$.company.source'),'') <> 'yfinance' GROUP BY symbol) m ON r.id = m.mid"):
            reasons = [x for x in json.loads(r["reasons"] or "[]") if not x.startswith("PROVISIONAL")]
            runs[r["symbol"]] = dict(
                sig=r["signal"], prov=bool(r["prov"]), st=r["status"], conf=r["confidence"], price=_r(r["price"], 2),
                fv=_r(r["fair_value"], 2), bb=_r(r["buy_below"], 2), sa=_r(r["sell_above"], 2),
                mos=_r(r["margin_of_safety"]), q=_r(r["quality_score"], 3), at=(r["run_at"] or "")[:16],
                why=(reasons[0] if reasons else "").replace("Data quality: ", ""), rep=r["report_path"],
                exp=bool(r["exp"]), src=("NSE" if (r["src"] or "").startswith("nse") else "Yahoo" if r["src"] == "yfinance"
                                         else (r["src"] or "")), per=r["latest_period"], tier=r["tier"],
                rate=_r(r["rate"], 3), impl=_r(r["impl"]), bg=_r(r["bg"]), mv=r["model_version"], cname=r["cname"],
                qc=[[c.get("name"), c.get("passed"), _r(c.get("value")) if isinstance(c.get("value"), (int, float)) else None,
                     c.get("rule")] for c in json.loads(r["qc"] or "[]")], pf=r["pf"], pfn=r["pfn"],
                rule=r["rule"], rtext=r["rtext"], btype=r["btype"], dqs=_r(r["dqs"], 0),
                dqf=json.loads(r["dqf"] or "[]")[:8], ipct=_r(r["ipct"], 0), line=r["line"],
                vlo=_r((json.loads(r["vals"] or "{}") or {}).get("25"), 2), vhi=_r((json.loads(r["vals"] or "{}") or {}).get("75"), 2),
                flags3=json.loads(r["flags3"] or "[]"))
    except sqlite3.OperationalError:
        pass  # no runs table yet
    from ..analysis import pipeline
    from ..nse import universe
    syms = universe.symbols(conn)
    aliases = {a for c in universe.companies(conn).values() for a in c.aliases}
    rated_only = sorted(set(runs) - set(syms) - aliases)   # rated (e.g. Nifty 50 / watchlist) without NSE filings imported
    today = date.today()
    companies = []
    results, failed, fresh = pipeline.run(conn, None, download=False, cfg=pipeline.load_cfg())
    fresh_out = {k: str(v) for k, v in fresh.items()}
    for res in results:
        t, scr = res.trend, res.screen
        s = t.symbol
        q, c = t.latest, t.compare
        snaps = [x for x in t.snapshots if x.assets is not None]
        s0 = snaps[0] if snaps else None
        fy = [p for p in t.periods if p.kind == "FY" and p.revenue is not None]
        rating = runs.get(s)
        if rating is None:
            if not fy:
                need = "Needs annual results: only quarterly filings loaded"
            elif (today - date.fromisoformat(fy[0].end)).days > max_age:
                need = f"Latest annual results ({fy[0].end}) older than {max_age} days"
            else:
                need = "Not rated yet: run 'Rate all' (menu 2)"
        else:
            need = None
        companies.append(dict(
            s=s, n=t.name, f=t.fmt, b=t.basis, v=t.verdict, sc=t.score,
            seq=bool(c.get("against")) and not str(c.get("against")).startswith("the same quarter"),
            lq=q.label if q else None, lqe=q.end if q else None,
            rev=_c(q.revenue) if q else None, np=_c(q.net_income) if q else None, core=_c(q.core) if q else None,
            exc=_c(q.exceptional) if q else None,
            m=_r((q.op_margin if q.op_margin is not None else q.margin)) if q else None,
            revd=_r(c.get("revenue")), prd=_r(c.get("profit")), md=_r(c.get("margin_change")), cmp=c.get("against", ""),
            la=_r(s0.liab_to_assets) if s0 else None, de=_r(s0.debt_to_equity) if s0 else None,
            ad=_r(c.get("assets")), ld=_r(c.get("liabilities")), ed=_r(c.get("equity")), bsn=len(snaps), yrs=len(fy),
            sig=[[sc, txt] for sc, txt in t.signals],
            per=[[p.label, p.start, p.end, _c(p.revenue), _c(p.op_profit), _c(p.core), _c(p.exceptional), _c(p.net_income),
                  _r(p.op_margin), _r(p.margin), _r(p.eps, 2)] for p in t.periods],
            bs=[[x.date, _c(x.assets), _c(x.liabilities), _c(x.equity), _c(x.debt), _c(x.cash), _r(x.liab_to_assets),
                 _r(x.debt_to_equity), _r(x.current_ratio, 2)] for x in snaps],
            r=rating, need=need, st=scr.status, why=scr.reasons, fl=[x for _, x in t.flags], fm=t.formerly,
            lender=t.lender, ocf=_r(t.ocf_ratio), fs=scr.fscore, fsn=scr.fscore_n, px=_r(scr.price, 2),
            mcap=_c(scr.mcap), adtv=_c(scr.adtv), pe=_r(scr.pe), pb=_r(scr.pb), ptb=_r(scr.ptb), eve=_r(scr.ev_ebit),
            ttm=scr.ttm_end, sec=scr.sector, vs={k: [_r(v[0]), _r(v[1]), v[2]] for k, v in scr.vs_sector.items()}))
    for s in rated_only:
        r = runs[s]
        companies.append(dict(s=s, n=r.get("cname") or s, f="", b="", v="INSUFFICIENT DATA", sc=0, seq=False, lq=None,
                              lqe=None, rev=None, np=None, core=None, exc=None, m=None, revd=None, prd=None, md=None,
                              cmp="", la=None, de=None, ad=None, ld=None, ed=None, bsn=0, yrs=0,
                              sig=[[0, "No NSE filings imported for this company: trend unavailable"]], per=[], bs=[],
                              r=r, need=None))
    calib = None
    cpath = PROJECT_ROOT / "reports" / "calibration.json"
    if cpath.exists():
        try:
            calib = json.loads(cpath.read_text())
        except ValueError:
            calib = None
    conn.close()
    return dict(calibration=calib, generated=datetime.now().strftime("%Y-%m-%d %H:%M"), status=status, fresh=fresh_out, periods=periods,
                companies=companies, failed=failed[:50], max_age=max_age)


MAIN_DB = PROJECT_ROOT / "data" / "investbot.db"


def out_paths(db_path: Path | None = None, out: Path | None = None):
    """(page, data file, live-status file). Only the main database owns reports/dashboard.html; any other DB
    (tests, scratch copies) writes beside itself."""
    db_path = Path(db_path) if db_path else MAIN_DB
    if out is None:
        out = DEFAULT_PATH if db_path.resolve() == MAIN_DB.resolve() else db_path.with_name(db_path.stem + "-dashboard.html")
    out = Path(out)
    return out, out.with_name(out.stem + "-data.js"), out.with_name(out.stem + "-live.js")


def _atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)  # atomic: a browser refresh never sees a half-written file


def write(db_path: Path | None = None, out: Path | None = None) -> Path:
    db_path = Path(db_path) if db_path else MAIN_DB
    page, data_js, _ = out_paths(db_path, out)
    data = collect(db_path)
    data["v"] = datetime.now().isoformat(timespec="seconds")
    page.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    _atomic(data_js, "window.__IB_DATA__=" + payload + ";")
    from ..v3.rules import config as _rules
    rc = _rules()["rules"]
    tpl = (TEMPLATE.replace("__BUYP__", f"{rc['buy_percentile']}th").replace("__EXPP__", f"{rc['expensive_percentile']}th")
           .replace("__MINQ__", f"{rc['min_quality']:.0%}").replace("__WATCHP__", f"{rc['watch_percentile']}th"))
    from .company import write_page
    write_page(page.parent)
    _atomic(page, tpl.replace("__DATAJS__", data_js.name).replace("__LIVEJS__", out_paths(db_path, out)[2].name))
    from .live import write_live
    write_live(db_path)
    return page


def load_data(page: Path) -> dict:
    """The data a page shows (tests, tooling)."""
    text = page.with_name(page.stem + "-data.js").read_text()
    return json.loads(text[len("window.__IB_DATA__="):-1])


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>investbot dashboard</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#14171c;--muted:#5d6673;--line:#e3e6ea;--good:#13795b;--goodbg:#e3f4ec;
--bad:#b42318;--badbg:#fdeceb;--warn:#a15c07;--warnbg:#fdf3e1;--neu:#475467;--neubg:#eef0f3;--acc:#2f5bd3}
*{box-sizing:border-box}body{margin:0;font:13.5px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink)}
header{padding:18px 24px 10px;display:flex;flex-wrap:wrap;gap:12px;align-items:baseline;justify-content:space-between}
h1{font-size:20px;margin:0}.sub{color:var(--muted);font-size:12.5px}
.live{display:inline-flex;gap:6px;align-items:center;background:var(--warnbg);color:var(--warn);padding:3px 10px;border-radius:99px;font-weight:600;font-size:12px}
.live i{width:8px;height:8px;border-radius:50%;background:var(--warn);animation:p 1.2s infinite}@keyframes p{50%{opacity:.25}}
main{padding:0 24px 40px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin-bottom:14px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.tile h3{margin:0 0 8px;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
.stack{display:flex;height:10px;border-radius:6px;overflow:hidden;background:var(--neubg);margin-bottom:8px}
.stack span{display:block;height:100%}
.legend{display:flex;flex-wrap:wrap;gap:4px 10px}
.legend button{border:0;background:none;padding:2px 4px;border-radius:6px;cursor:pointer;font:inherit;color:var(--ink);display:flex;gap:5px;align-items:center}
.legend button:hover{background:var(--neubg)}.legend button.on{background:#dfe6fb;outline:1px solid var(--acc)}
.dot{width:9px;height:9px;border-radius:3px;display:inline-block}.legend b{font-variant-numeric:tabular-nums}
.filters{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 14px;display:flex;flex-wrap:wrap;gap:10px 16px;align-items:center;position:sticky;top:0;z-index:5}
.filters label{display:flex;gap:6px;align-items:center;color:var(--muted);font-size:12.5px}
input[type=search],input[type=number],select{font:inherit;padding:5px 8px;border:1px solid var(--line);border-radius:8px;background:#fff;color:var(--ink)}
input[type=search]{width:220px}input[type=number]{width:80px}
.btn{font:inherit;border:1px solid var(--line);background:#fff;border-radius:8px;padding:5px 10px;cursor:pointer}.btn:hover{background:var(--neubg)}
.count{margin-left:auto;color:var(--muted)}
table{width:100%;border-collapse:separate;border-spacing:0;background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;margin-top:12px}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:middle;white-space:nowrap}
th{font-size:11.5px;text-transform:uppercase;letter-spacing:.03em;color:var(--muted);background:#fafbfc;cursor:pointer;user-select:none;position:sticky;top:0}
th.num,td.num{text-align:right;font-variant-numeric:tabular-nums}
tbody tr{cursor:pointer}tbody tr:hover{background:#f3f6fd}
.sym{font-weight:650}.nm{color:var(--muted);font-size:12px;max-width:220px;overflow:hidden;text-overflow:ellipsis;display:block}
.badge{display:inline-block;padding:2px 8px;border-radius:99px;font-size:11.5px;font-weight:650}
.g{background:var(--goodbg);color:var(--good)}.r{background:var(--badbg);color:var(--bad)}.w{background:var(--warnbg);color:var(--warn)}.n{background:var(--neubg);color:var(--neu)}
.up{color:var(--good)}.dn{color:var(--bad)}.mu{color:var(--muted)}
.short{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px;margin-bottom:14px}
.sl{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.sl h3{margin:0 0 2px;font-size:14px}.sl p{margin:0 0 8px;color:var(--muted);font-size:12px}
.sl ol{margin:0;padding-left:20px}.sl li{padding:3px 0;cursor:pointer}.sl li:hover{color:var(--acc)}
.sl .btn{margin-top:8px;font-size:12px}.tag{font-size:10.5px;padding:1px 6px;border-radius:6px;background:var(--neubg);color:var(--neu);margin-left:4px;font-weight:600}
.banner{background:#eef3ff;border:1px solid #cdd9fb;color:#1d3a8a;border-radius:12px;padding:10px 14px;margin-bottom:14px;font-size:13px}
.rw{display:block;font-size:11px;color:var(--muted);max-width:190px;overflow:hidden;text-overflow:ellipsis}
.why{max-width:330px;overflow:hidden;text-overflow:ellipsis;color:var(--muted);font-size:12px}
.vbar{position:relative;width:110px;height:8px;background:var(--neubg);border-radius:4px;display:inline-block;vertical-align:middle;margin-left:6px}
.vbar .fv{position:absolute;left:50%;top:-3px;width:2px;height:14px;background:var(--ink)}
.vbar .pr{position:absolute;top:0;height:8px;border-radius:4px}
.score{display:inline-block;width:46px;height:6px;background:var(--neubg);border-radius:3px;position:relative;vertical-align:middle;margin-left:6px}
.score i{position:absolute;top:0;height:6px;border-radius:3px}
.more{display:block;margin:12px auto}
aside{position:fixed;top:0;right:0;width:min(760px,96vw);height:100vh;background:#fff;border-left:1px solid var(--line);box-shadow:-8px 0 30px #0002;transform:translateX(102%);transition:transform .18s;overflow:auto;z-index:20;padding:18px 22px}
aside.open{transform:none}aside h2{margin:0 0 4px;font-size:18px}aside h4{margin:18px 0 6px;font-size:12px;text-transform:uppercase;color:var(--muted);letter-spacing:.04em}
aside table{margin-top:4px;font-size:12.5px}aside td,aside th{padding:5px 8px;position:static}
.x{position:absolute;right:16px;top:14px}.sigs{list-style:none;padding:0;margin:0}.sigs li{padding:3px 0}
.kv{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}.kv div{background:var(--bg);border-radius:8px;padding:8px 10px}.kv b{display:block;font-size:15px}
.note{background:var(--neubg);border-radius:8px;padding:8px 10px;color:var(--neu);font-size:12.5px;margin-top:8px}
footer{color:var(--muted);font-size:12px;margin-top:16px}
/* live toolbar + job card + change feed */
[data-theme=dark]{--bg:#0f1217;--card:#171b22;--ink:#e6e9ef;--muted:#98a2b3;--line:#2a303a;--goodbg:#0f2f24;--good:#4cc79a;
 --badbg:#3a1714;--bad:#f2867b;--warnbg:#3a2a0f;--warn:#f0b65a;--neubg:#232934;--neu:#b3bcc9;--acc:#7b9cf2}
[data-theme=dark] th{background:#1c2129}[data-theme=dark] tbody tr:hover{background:#1e2530}
[data-theme=dark] input,[data-theme=dark] select,[data-theme=dark] .btn{background:#1c2129;color:var(--ink);border-color:var(--line)}
[data-theme=dark] aside{background:#151920}[data-theme=dark] .banner{background:#162142;border-color:#2b3f7a;color:#c9d6ff}
[data-theme=dark] .legend button.on{background:#22305a}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.pill{display:inline-flex;gap:6px;align-items:center;padding:4px 11px;border-radius:99px;font-weight:650;font-size:12px}
.pill i{width:8px;height:8px;border-radius:50%;background:currentColor}
.pill.on{background:var(--goodbg);color:var(--good)}.pill.on i{animation:p 1.4s infinite}
.pill.off{background:var(--neubg);color:var(--neu)}.pill.warn{background:var(--warnbg);color:var(--warn)}
.switch{position:relative;width:36px;height:20px;display:inline-block}.switch input{opacity:0;width:0;height:0}
.switch span{position:absolute;inset:0;background:#c3c8d0;border-radius:99px;cursor:pointer;transition:.15s}
.switch span:before{content:"";position:absolute;width:16px;height:16px;left:2px;top:2px;background:#fff;border-radius:50%;transition:.15s}
.switch input:checked+span{background:var(--good)}.switch input:checked+span:before{transform:translateX(16px)}
.tb-l{display:flex;gap:6px;align-items:center;color:var(--muted);font-size:12.5px}
.job{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-bottom:14px;display:grid;grid-template-columns:1fr auto;gap:6px 18px;align-items:center}
.job h3{margin:0;font-size:14px;display:flex;gap:8px;align-items:center}.job .kpis{display:flex;gap:18px;color:var(--muted);font-size:12.5px;flex-wrap:wrap}
.job .kpis b{color:var(--ink);font-variant-numeric:tabular-nums}
.pbar{grid-column:1/-1;height:10px;background:var(--neubg);border-radius:99px;overflow:hidden}
.pbar i{display:block;height:100%;background:linear-gradient(90deg,var(--good),#3bb38a);border-radius:99px;transition:width .6s}
.job.idle{display:flex;justify-content:space-between;padding:8px 14px;color:var(--muted);font-size:12.5px}
.feed{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 14px;margin-bottom:14px}
.feed h3{margin:0 0 6px;font-size:13px;display:flex;justify-content:space-between}.feed ul{list-style:none;margin:0;padding:0;max-height:160px;overflow:auto}
.feed li{padding:3px 0;font-size:12.5px;cursor:pointer;border-bottom:1px dashed var(--line)}.feed li:hover{color:var(--acc)}
@keyframes fl{0%{background:#fff3b0}100%{background:transparent}}tr.flash td{animation:fl 6s ease-out}
[data-theme=dark] tr.flash td{animation:none;background:#3a3412}
.toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%) translateY(80px);background:#14171c;color:#fff;padding:9px 16px;border-radius:10px;font-size:13px;transition:transform .25s;z-index:30}
.toast.show{transform:translateX(-50%) translateY(0)}
</style></head><body>
<header><div><h1>investbot · NSE companies</h1><div class="sub" id="sub"></div></div><div class="toolbar" id="toolbar"></div></header>
<main>
<div id="job"></div>
<div class="tiles" id="tiles"></div>
<div id="banner"></div>
<div class="short" id="short"></div>
<div id="feed"></div>
<div class="filters">
 <input type="search" id="q" placeholder="Search symbol or company…">
 <label>Type <select id="fmt"><option value="">All</option><option value="INDAS">Companies</option><option value="BANKING">Banks</option><option value="NBFC">NBFCs</option><option value="NONINDAS">Non-Ind AS</option></select></label>
 <label>Min quarterly revenue ₹cr <input type="number" id="minrev" min="0" step="10" placeholder="0"></label>
 <label title="Hide merged/delisted, small or illiquid, excluded and needs-review companies"><input type="checkbox" id="okonly"> Tradable &amp; liquid only</label>
 <label><input type="checkbox" id="prof"> Core profit positive</label>
 <label><input type="checkbox" id="hasbs"> Has balance sheet</label>
 <label><input type="checkbox" id="rated"> Valued only</label>
 <label>Sort <select id="sort">
  <option value="sc">Trend score</option><option value="revd">Revenue growth</option><option value="prd">Core profit growth</option>
  <option value="md">Margin change</option><option value="mos">Margin of safety</option><option value="rev">Quarterly revenue</option>
  <option value="la">Liabilities / assets</option><option value="s">Symbol</option></select></label>
 <button class="btn" id="dir" title="Sort direction">↓</button>
 <button class="btn" id="reset">Reset</button><button class="btn" id="csv">Export CSV</button>
 <span class="count" id="count"></span>
</div>
<table><thead><tr>
 <th data-k="s">Company</th><th data-k="sc">Trend</th><th data-k="rev" class="num">Qtr revenue</th><th data-k="revd" class="num">Revenue Δ</th>
 <th data-k="prd" class="num">Core profit Δ</th><th data-k="m" class="num">Margin</th><th data-k="pe" class="num" title="Price / last four quarters' profit; market cap">P/E · Mcap</th>
 <th data-k="sig">Rating</th><th data-k="mos">Price vs fair value</th><th>Key signals</th></tr></thead><tbody id="rows"></tbody></table>
<button class="btn more" id="more">Show more</button>
<footer id="foot"></footer>
</main>
<aside id="panel"></aside><div class="toast" id="toast"></div>
<script>document.documentElement.dataset.theme=localStorage.getItem("ib-theme")||(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light")</script>
<script src="__DATAJS__"></script>
<script>
const DATA_JS="__DATAJS__", LIVE_JS="__LIVEJS__";
let D=window.__IB_DATA__||{companies:[],status:{},periods:[],failed:[],generated:"—",max_age:470,v:null};
let C=D.companies;
const TRENDS=["IMPROVING","IMPROVING (mixed)","STABLE","MIXED","DETERIORATING","INSUFFICIENT DATA","EXCLUDED"];
const TCOL={"IMPROVING":"#13795b","IMPROVING (mixed)":"#6bbf9b","STABLE":"#98a2b3","MIXED":"#e0a43a","DETERIORATING":"#b42318","INSUFFICIENT DATA":"#d0d5dd","EXCLUDED":"#667085"};
const TCLS={"IMPROVING":"g","IMPROVING (mixed)":"g","STABLE":"n","MIXED":"w","DETERIORATING":"r","INSUFFICIENT DATA":"n","EXCLUDED":"n"};
const STATS=["OK","NEEDS REVIEW","SMALL / ILLIQUID","EXCLUDED","NOT TRADED"];
const SCOL={"OK":"#13795b","NEEDS REVIEW":"#e0a43a","SMALL / ILLIQUID":"#98a2b3","EXCLUDED":"#667085","NOT TRADED":"#b42318"};
const SCLS={"OK":"g","NEEDS REVIEW":"w","SMALL / ILLIQUID":"n","EXCLUDED":"n","NOT TRADED":"r"};
const RATINGS=["BUY","WATCH","HOLD","EXPENSIVE","AVOID","SELL","NOT RATED","NO SIGNAL"];
const RCOL={"BUY":"#13795b","WATCH":"#2b6cb0","HOLD":"#e0a43a","EXPENSIVE":"#c05621","SELL":"#b42318","AVOID":"#7a271a","NO SIGNAL":"#98a2b3","NOT RATED":"#d0d5dd"};
const RCLS={"BUY":"g","WATCH":"g","HOLD":"w","EXPENSIVE":"r","SELL":"r","AVOID":"r","NO SIGNAL":"n","NOT RATED":"n"};
const VALS=["UNDERVALUED","FAIRLY VALUED","OVERVALUED","NOT VALUED"];
const VCOL={"UNDERVALUED":"#13795b","FAIRLY VALUED":"#e0a43a","OVERVALUED":"#b42318","NOT VALUED":"#d0d5dd"};
const rating=c=>c.r?c.r.sig:"NOT RATED", valn=c=>c.r&&c.r.st&&c.r.st!=="UNKNOWN"?c.r.st:"NOT VALUED";
const esc=s=>String(s??"").replace(/[&<>"]/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[m]));
const pct=(x,d=0)=>x==null?"—":(x>0?"+":"")+(x*100).toFixed(d)+"%", pc=(x,d=1)=>x==null?"—":(x*100).toFixed(d)+"%";
const cr=x=>x==null?"—":"₹"+Number(x).toLocaleString("en-IN",{maximumFractionDigits:x<100&&x>-100?1:0})+" cr";
const rs=x=>x==null?"—":"₹"+Number(x).toLocaleString("en-IN",{maximumFractionDigits:2});
const cls=x=>x==null?"mu":x>0.05?"up":x<-0.05?"dn":"";
const KEY="investbot-dash";
const PRESETS={
  buy:{t:"Buy candidates",d:"BUY (rule 5): price at or below the value at __BUYP__-percentile growth, quality ≥__MINQ__, trend not deteriorating.",
       f:c=>c.r&&c.r.sig==="BUY",k:c=>-(c.r.mos??-9)},
  accum:{t:"Watch list",d:"WATCH (rule 7): cheap at __WATCHP__-percentile growth, but quality or the trend fails: wait for it to improve.",
       f:c=>c.r&&c.r.sig==="WATCH",k:c=>-(c.r.mos??-9)},
  sell:{t:"Expensive or avoid",d:"EXPENSIVE (rule 6): price above the value even at __EXPP__-percentile growth. AVOID (rule 4): a red flag fired.",
       f:c=>c.r&&["EXPENSIVE","AVOID","SELL"].includes(c.r.sig),k:c=>(c.r.mos??9)}};
let st=Object.assign({preset:"",q:"",fmt:"",minrev:"",prof:false,hasbs:false,rated:false,okonly:true,sort:"sc",dir:-1,trend:[],rating:[],val:[],stat:[],shown:150},JSON.parse(localStorage.getItem(KEY)||"{}"));
const save=()=>localStorage.setItem(KEY,JSON.stringify(st));

function header(){
  const s=D.status;
  document.getElementById("sub").innerHTML=`${C.length.toLocaleString()} companies · ${(s.ok||0).toLocaleString()} filings parsed${s.error?` · ${s.error} failed`:""} · data built ${esc(D.generated)} · latest periods: `+
    D.periods.slice(0,4).map(p=>`${esc(p.period_ended)} ${esc(p.relating_to||"")} (${p.companies})`).join(", ")+(D.periods.length>4?" …":"");
}
// ---- live tracking: poll the small status file; reload the data file in place only when it changed ----
const LV={auto:localStorage.getItem("ib-auto")!=="off",every:+(localStorage.getItem("ib-every")||10),left:1,live:null,seen:0,missing:false,
  open:null,changed:{},feed:JSON.parse(sessionStorage.getItem("ib-feed")||"[]")};
function load(src,ok,fail){const e=document.createElement("script");e.src=src+"?t="+Date.now();
  e.onload=()=>{e.remove();ok&&ok()};e.onerror=()=>{e.remove();fail&&fail()};document.head.appendChild(e)}
window.__ibLive=x=>{LV.live=x;LV.seen=Date.now();LV.missing=false;drawJob();
  if(x.data_v&&LV.dataV&&x.data_v!==LV.dataV)reloadData(x.data_v);LV.dataV=LV.dataV||x.data_v;};
function poll(force){if(!force&&(!LV.auto||document.hidden))return;load(LIVE_JS,null,()=>{LV.missing=true;drawToolbar();drawJob()})}
function reloadData(v){
  load(DATA_JS,()=>{const nd=window.__IB_DATA__;if(!nd||nd.v===D.v){LV.dataV=v;return}
    const old=new Map(C.map(c=>[c.s,c])),now=Date.now(),hm=new Date().toTimeString().slice(0,5);let n=0;
    nd.companies.forEach(c=>{const o=old.get(c.s);const msg=[];
      if(!o)msg.push("added");else{
        if(rating(o)!==rating(c))msg.push(`${rating(o)} → <b>${rating(c)}</b>`);
        if(o.v!==c.v)msg.push(`trend ${o.v.toLowerCase()} → <b>${c.v.toLowerCase()}</b>`);
        if(valn(o)!==valn(c))msg.push(`${valn(o).toLowerCase()} → <b>${valn(c).toLowerCase()}</b>`);}
      if(msg.length){n++;LV.changed[c.s]=now;LV.feed.unshift({t:hm,s:c.s,m:msg.join(" · ")})}});
    LV.feed=LV.feed.slice(0,150);sessionStorage.setItem("ib-feed",JSON.stringify(LV.feed));
    D=nd;C=nd.companies;LV.dataV=v;
    const ps=document.getElementById("panel"),top=ps.scrollTop;
    header();tiles();banner();shortlist();render();drawFeed();
    if(LV.open&&ps.classList.contains("open")){detail(LV.open);ps.scrollTop=top}
    toast(n?`Data updated: ${n.toLocaleString()} compan${n===1?"y":"ies"} changed`:"Data updated");
  });
}
function toast(t){const e=document.getElementById("toast");e.textContent=t;e.classList.add("show");clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove("show"),3500)}
const ago=ms=>ms<5e3?"just now":ms<6e4?`${Math.round(ms/1e3)}s ago`:ms<36e5?`${Math.round(ms/6e4)} min ago`:`${Math.round(ms/36e5)} h ago`;
const mins=m=>m==null?"—":m<1?"<1 min":m<90?`${Math.round(m)} min`:`${Math.floor(m/60)} h ${Math.round(m%60)} min`;
// Controls are built ONCE (rebuilding them every second swallowed clicks and closed the dropdown);
// the 1-second tick only rewrites the status pill and the countdown text.
function buildToolbar(){
  document.getElementById("toolbar").innerHTML=`<span id="pill"></span><span class="tb-l" id="tbtext"></span>
   <label class="tb-l" title="Auto-refresh: keep the dashboard in sync while imports and ratings run"><span class="switch"><input type="checkbox" id="auto"><span></span></span>Auto-refresh</label>
   <label class="tb-l">every <select id="every">${[5,10,30,60,300].map(x=>`<option value="${x}">${x<60?x+" s":x/60+" min"}</option>`).join("")}</select></label>
   <button class="btn" id="now" title="Check for new data now">↻ Refresh now</button>
   <button class="btn" id="theme" title="Light / dark"></button>`;
  const a=document.getElementById("auto"),ev=document.getElementById("every"),th=document.getElementById("theme");
  a.checked=LV.auto;ev.value=String(LV.every);
  a.onchange=()=>{LV.auto=a.checked;localStorage.setItem("ib-auto",LV.auto?"on":"off");LV.left=1;
    toast(LV.auto?"Auto-refresh on":"Auto-refresh off: use ↻ Refresh now");drawToolbar()};
  ev.onchange=()=>{LV.every=+ev.value;localStorage.setItem("ib-every",LV.every);LV.left=LV.every;drawToolbar()};
  document.getElementById("now").onclick=()=>{poll(true);load(DATA_JS,()=>{if(window.__IB_DATA__&&window.__IB_DATA__.v!==D.v)reloadData(LV.live&&LV.live.data_v);else toast("Already up to date")})};
  const sym=()=>th.textContent=document.documentElement.dataset.theme==="dark"?"☀︎":"☾";sym();
  th.onclick=()=>{const t=document.documentElement.dataset.theme==="dark"?"light":"dark";document.documentElement.dataset.theme=t;localStorage.setItem("ib-theme",t);sym()};
}
function drawToolbar(){
  const L=LV.live,fresh=L&&Date.now()-LV.seen<3*LV.every*1000+5000;
  document.getElementById("pill").innerHTML=!LV.auto?`<span class="pill off"><i></i>Paused</span>`:LV.missing?`<span class="pill warn" title="No live file next to the page yet: it appears with the next import / rating / dashboard rebuild"><i></i>Waiting for live file</span>`
    :fresh?`<span class="pill on"><i></i>Live</span>`:`<span class="pill off"><i></i>Connecting…</span>`;
  document.getElementById("tbtext").textContent=(LV.auto?`next check in ${LV.left}s`:"auto-refresh off")+(LV.seen?` · checked ${ago(Date.now()-LV.seen)}`:"");
  const a=document.getElementById("auto");if(a.checked!==LV.auto)a.checked=LV.auto;
}
function drawJob(){
  const el=document.getElementById("job"),L=LV.live;
  if(!L){el.innerHTML="";return}
  const j=L.job,f=L.filings||{},pend=f.pending||0,jobLive=j&&!j.finished&&j.updated&&Date.now()-Date.parse(j.updated)<120000;
  if(jobLive){const p=j.total?100*j.done/j.total:0;
    el.innerHTML=`<div class="job"><h3><span class="pill on"><i></i>Running</span>${esc(j.name)}</h3><div class="mu">${p.toFixed(1)}%</div>
     <div class="pbar"><i style="width:${p}%"></i></div>
     <div class="kpis"><span><b>${j.done.toLocaleString()}</b> / ${j.total.toLocaleString()}</span><span>ok <b>${(j.ok||0).toLocaleString()}</b></span>
      <span>errors <b class="${j.errors?"dn":""}">${j.errors||0}</b></span><span><b>${j.per_min??"—"}</b>/min</span><span>ETA <b>${mins(j.eta_min)}</b></span>
      <span>started ${ago(Date.now()-Date.parse(j.started))}</span>${j.note?`<span>${esc(j.note)}</span>`:""}</div></div>`;return}
  if(pend&&L.rate_per_min>0){const tot=(f.ok||0)+(f.error||0)+pend,done=tot-pend,p=100*done/tot;
    el.innerHTML=`<div class="job"><h3><span class="pill on"><i></i>Import running</span>NSE filings</h3><div class="mu">${p.toFixed(1)}%</div>
     <div class="pbar"><i style="width:${p}%"></i></div>
     <div class="kpis"><span>parsed <b>${(f.ok||0).toLocaleString()}</b></span><span>to go <b>${pend.toLocaleString()}</b></span>
      <span>errors <b class="${f.error?"dn":""}">${f.error||0}</b></span><span><b>${L.rate_per_min}</b>/min</span><span>ETA <b>${mins(L.eta_min)}</b></span>
      <span>companies rated today <b>${(L.rated_today||0).toLocaleString()}</b></span></div></div>`;return}
  el.innerHTML=`<div class="job idle"><span>No job running${j&&j.finished?` · last: ${esc(j.name)} finished ${ago(Date.now()-Date.parse(j.updated))}${j.note?` (${esc(j.note)})`:""}`:""}${pend?` · ${pend.toLocaleString()} filings still pending (import paused)`:""}</span>
    <span>${(f.ok||0).toLocaleString()} filings parsed · ${(L.rated_today||0).toLocaleString()} companies rated today</span></div>`;
}
function drawFeed(){
  const el=document.getElementById("feed");
  if(!LV.feed.length){el.innerHTML="";return}
  el.innerHTML=`<div class="feed"><h3><span>Changes since you opened the dashboard <span class="mu">(${LV.feed.length})</span></span><button class="btn" id="clrfeed" style="font-size:11.5px;padding:2px 8px">Clear</button></h3>
   <ul>${LV.feed.map(x=>`<li data-s="${esc(x.s)}"><span class="mu">${x.t}</span> <b>${esc(x.s)}</b> ${x.m}</li>`).join("")}</ul></div>`;
  el.querySelectorAll("li").forEach(li=>li.onclick=()=>detail(li.dataset.s));
  document.getElementById("clrfeed").onclick=()=>{LV.feed=[];sessionStorage.removeItem("ib-feed");drawFeed()};
}
function startLive(){
  buildToolbar();drawToolbar();poll(true);drawFeed();
  setInterval(()=>{if(LV.auto&&--LV.left<=0){LV.left=LV.every;poll()}drawToolbar()},1000);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden&&LV.auto)poll(true)});
}
function tile(title,keys,colors,get,field){
  const n={};keys.forEach(k=>n[k]=0);C.forEach(c=>{const k=get(c);n[k]=(n[k]||0)+1});
  const tot=C.length||1;
  return `<div class="tile"><h3>${title}</h3><div class="stack">${keys.map(k=>n[k]?`<span title="${k}: ${n[k]}" style="width:${100*n[k]/tot}%;background:${colors[k]}"></span>`:"").join("")}</div>
  <div class="legend">${keys.map(k=>`<button data-f="${field}" data-v="${k}" class="${st[field].includes(k)?"on":""}"><span class="dot" style="background:${colors[k]}"></span>${k.toLowerCase()} <b>${n[k]||0}</b></button>`).join("")}</div></div>`;
}
function tiles(){
  const el=document.getElementById("tiles");
  st.stat=st.stat||[];el.innerHTML=tile("Tradability",STATS,SCOL,c=>c.st||"OK","stat")+tile("Business trend (latest quarter)",TRENDS,TCOL,c=>c.v,"trend")+tile("Rating",RATINGS,RCOL,rating,"rating")+tile("Valuation",VALS,VCOL,valn,"val");
  el.querySelectorAll("button").forEach(b=>b.onclick=()=>{const f=b.dataset.f,v=b.dataset.v,a=st[f];
    st[f]=a.includes(v)?a.filter(x=>x!==v):[...a,v];st.shown=150;save();tiles();render();});
}
function filtered(){
  const q=st.q.trim().toLowerCase(),mr=parseFloat(st.minrev)||0;
  let r=C.filter(c=>(!q||c.s.toLowerCase().includes(q)||c.n.toLowerCase().includes(q))&&(!st.fmt||c.f===st.fmt)&&
    (!mr||(c.rev||0)>=mr)&&(!st.okonly||!c.st||c.st==="OK")&&(!(st.stat||[]).length||st.stat.includes(c.st||"OK"))&&(!st.prof||(c.core??c.np??-1)>0)&&(!st.hasbs||c.bsn>0)&&(!st.rated||c.r)&&
    (!st.preset||PRESETS[st.preset].f(c))&&(!st.trend.length||st.trend.includes(c.v))&&(!st.rating.length||st.rating.includes(rating(c)))&&(!st.val.length||st.val.includes(valn(c))));
  const k=st.sort,g=c=>k==="mos"?(c.r?c.r.mos:null):k==="sig"?RATINGS.indexOf(rating(c)):c[k];
  r.sort((a,b)=>{const x=g(a),y=g(b);if(x==null&&y==null)return a.s<b.s?-1:1;if(x==null)return 1;if(y==null)return -1;
    return (typeof x==="string"?x.localeCompare(y):x-y)*st.dir||(a.s<b.s?-1:1)});
  return r;
}
function vbar(r){
  if(!r||r.fv==null||r.price==null)return "";
  const ratio=r.price/r.fv, x=Math.max(0,Math.min(100,50*ratio)), col=ratio<=0.7?"#13795b":ratio<=1.1?"#e0a43a":"#b42318";
  const left=Math.min(50,x),w=Math.abs(x-50)||2;
  return `<span class="vbar" title="price ${rs(r.price)} vs fair value ${rs(r.fv)} (${(ratio*100).toFixed(0)}% of fair value)"><span class="pr" style="left:${left}%;width:${w}%;background:${col}"></span><span class="fv"></span></span>`;
}
function scorebar(sc){const w=Math.min(50,Math.abs(sc)*10);return `<span class="score"><i style="${sc>=0?`left:50%`:`right:50%`};width:${w}%;background:${sc>0?"#13795b":sc<0?"#b42318":"#98a2b3"}"></i></span>`}
const needShort=n=>!n?"":n.startsWith("Needs annual")?"needs annual results":n.startsWith("Latest annual")?"annual results too old":"not rated yet";
const shortSig=t=>t.replace(/ vs (earlier qtrs this FY|YoY|QoQ)/,"").replace(" (pre-tax, before one-offs)","").replace(" (excluded from core profit)","")
  .replace(/ \(\d{4}-\d\d-\d\d → \d{4}-\d\d-\d\d\)/,"").replace("this quarter","");
function keysig(c){
  // The revenue / profit % columns already show those moves: surface what they do not.
  const extra=c.sig.filter(([s,t])=>!/^(Revenue|Core profit( \(pre-tax, before one-offs\))?|Net profit) [+-]\d/.test(t)&&!/^(Operating|Net) margin/.test(t));
  return extra.sort((a,b)=>Math.abs(b[0])-Math.abs(a[0])||b[0]-a[0]).slice(0,2)
    .map(([s,t])=>`<span class="${s>0?"up":s<0?"dn":"mu"}">${s>0?"▲":s<0?"▼":"•"}</span> ${esc(shortSig(t))}`).join("<br>")||'<span class="mu">—</span>';
}
function row(c){
  const r=c.r,rt=rating(c),why=r?r.why:c.need;
  const val=r&&r.st&&r.st!=="UNKNOWN"?`<span class="badge ${r.st==="UNDERVALUED"?"g":r.st==="OVERVALUED"?"r":"w"}">${r.st.toLowerCase()}</span>`:"";
  const price=r&&r.vlo!=null?`<span class="mu">${rs(r.price)} vs ${rs(r.vlo)}–${rs(r.vhi)}</span>${vbar(r)}`:r&&r.fv!=null?`<span class="mu">${rs(r.price)} vs ${rs(r.fv)}</span>${vbar(r)}`:r&&r.price!=null?`<span class="mu">${rs(r.price)}</span>`:"";
  return `<tr data-s="${esc(c.s)}"${LV.changed[c.s]&&Date.now()-LV.changed[c.s]<15000?' class="flash"':""}><td><span class="sym">${esc(c.s)}</span><span class="nm">${esc(c.n)}</span></td>
  <td><span class="badge ${TCLS[c.v]}">${esc(c.v.toLowerCase())}</span>${scorebar(c.sc)}${c.st&&c.st!=="OK"?`<span class="tag" title="${esc((c.why||[]).join(" | "))}">${esc(c.st.toLowerCase())}</span>`:""}${(c.fl||[]).length?`<span class="tag" title="${esc(c.fl.join(" | "))}">⚑ ${c.fl.length}</span>`:""}${c.seq?'<span class="tag" title="Compared with the earlier quarters of the same year (no year-ago quarter loaded): seasonality not removed">seasonal?</span>':""}</td>
  <td class="num">${cr(c.rev)}<div class="mu" style="font-size:11px">${esc(c.lq||"")}</div></td>
  <td class="num ${cls(c.revd)}">${pct(c.revd)}</td><td class="num ${cls(c.prd)}">${pct(c.prd)}</td>
  <td class="num">${pc(c.m)}<div class="${cls(c.md&&c.md*5)}" style="font-size:11px">${c.md==null?"":(c.md>0?"+":"")+(c.md*100).toFixed(1)+" pp"}</div></td>
  <td class="num">${c.pe==null?"—":c.pe.toFixed(1)+"×"}<div class="mu" style="font-size:11px">${c.mcap==null?"":cr(c.mcap)}</div></td>
  <td title="${esc(why)}"><span class="badge ${RCLS[rt]}">${esc(rt.toLowerCase())}${r&&r.sig==="NOT RATED"&&r.st?": "+esc(r.st):""}${r&&r.prov?" (prov.)":""}${r&&r.exp?" · expensive":""}</span>${r&&r.rule?`<span class="tag" title="${esc(r.rtext||"")}">rule ${esc(r.rule)}</span>`:""} ${val}<span class="rw">${r?`${esc(r.src)} ${esc((r.per||"").slice(0,7))}${r.tier?` · ${esc(r.tier)} tier`:""}${r.q!=null?` · quality ${(r.q*100).toFixed(0)}%`:""}`:esc(needShort(c.need))}</span></td>
  <td>${price}</td><td class="why" style="white-space:normal;font-size:12px">${keysig(c)}</td></tr>`;
}
function render(){
  const r=filtered();
  document.getElementById("count").textContent=`Showing ${Math.min(st.shown,r.length).toLocaleString()} of ${r.length.toLocaleString()} (${C.length.toLocaleString()} total)`;
  document.getElementById("rows").innerHTML=r.slice(0,st.shown).map(row).join("");
  document.getElementById("more").style.display=r.length>st.shown?"block":"none";
  document.querySelectorAll("#rows tr").forEach(tr=>tr.onclick=()=>detail(tr.dataset.s));
  document.getElementById("dir").textContent=st.dir<0?"↓":"↑";
}
// Plain-language reading of rating + valuation together (the two answer different questions).
function meaning(r){
  const fails=(r.qc||[]).filter(x=>x[1]===false).map(x=>x[0]);
  const q=r.q==null?"":`quality ${(r.q*100).toFixed(0)}%`;
  const M={
   "BUY":`<b>Cheap and a good business.</b> Price is at least 30% below fair value and the quality checklist passes. This is what the model is built to find.`,
   "AVOID":`<b>Cheap, but the business fails the quality bar (${q}).</b> "Undervalued" answers <i>is the price low?</i>; AVOID answers <i>is it a business worth owning for years?</i> Low price + weak economics = value-trap risk: the market may be right that earnings will shrink${r.impl!=null?` (the price implies owner earnings changing ${pct(r.impl,1)} a year)`:""}. Failed: ${esc(fails.join(", ")||"see table")}. Buy only if you have a specific reason to believe those will improve.`,
   "HOLD":r.exp?`<b>Good business, expensive price.</b> Above even the optimistic value, but quality is intact and the trend is not deteriorating: keep if you own it, do not add.`:
          `<b>Neither cheap enough to buy nor expensive enough to sell.</b> Keep if owned; buy only below the buy-below price.`,
   "SELL":`<b>Expensive and weakening</b> (or quality broken${fails.length?`: ${esc(fails.slice(0,3).join(", "))}`:""}). The case for holding is gone.`,
   "NO SIGNAL":`<b>Not enough reliable data to judge.</b>`};
  if(r.rule){   // model v3: the rule that fired is the explanation
    const V3={"BUY":`<b>Buy (rule 5).</b> The price is at or below the value at conservative (__BUYP__-percentile) growth, quality is at least __MINQ__ and the trend is not deteriorating.`,
     "WATCH":`<b>Watch (rule 7).</b> Cheap at median growth, but quality or the trend fails. Wait for it to improve before buying.`,
     "HOLD":`<b>Hold (rule 8).</b> The price is inside the plausible value range: neither a bargain nor priced for heroic growth.`,
     "EXPENSIVE":`<b>Expensive (rule 6).</b> The price is above the value even at __EXPP__-percentile growth: it assumes growth that few companies of this size and recent growth achieved.`,
     "AVOID":`<b>Avoid (rule 4): a red flag fired.</b> ${esc((r.flags3||[]).join(" · "))}`,
     "NOT RATED":`<b>Not rated (rule ${esc(r.rule)}: ${esc(r.st)}).</b> ${esc(r.rtext||"")}.`};
    return V3[r.sig]||"";
  }
  return M[r.sig]||"";
}
function detail(sym){
  const c=C.find(x=>x.s===sym);if(!c)return;LV.open=sym;const r=c.r,p=document.getElementById("panel");
  const sig=c.sig.map(([s,t])=>`<li><span class="${s>0?"up":s<0?"dn":"mu"}">${s>1?"▲▲":s>0?"▲":s<-1?"▼▼":s<0?"▼":"•"}</span> ${esc(t)}</li>`).join("")||"<li class='mu'>No signals</li>";
  const per=c.per.map(x=>`<tr><td>${esc(x[0])}</td><td class="num">${cr(x[3])}</td><td class="num">${cr(x[5])}</td><td class="num">${cr(x[6])}</td><td class="num">${cr(x[7])}</td><td class="num">${pc(x[8])}</td><td class="num">${x[10]??"—"}</td></tr>`).join("");
  const bs=c.bs.map(x=>`<tr><td>${esc(x[0])}</td><td class="num">${cr(x[1])}</td><td class="num">${cr(x[2])}</td><td class="num">${cr(x[3])}</td><td class="num">${cr(x[4])}</td><td class="num">${cr(x[5])}</td><td class="num">${pc(x[6],0)}</td><td class="num">${x[7]??"—"}</td><td class="num">${x[8]??"—"}</td></tr>`).join("");
  const val=r?`<div class="kv"><div>Rating<b>${esc(r.sig)}${r.prov?" (prov.)":""}</b></div><div>Valuation<b>${esc((r.st||"").toLowerCase())}</b></div>
    <div>Price<b>${rs(r.price)}</b></div><div>Fair value<b>${rs(r.fv)}</b></div><div>Buy below<b>${rs(r.bb)}</b></div><div>Sell above<b>${rs(r.sa)}</b></div>
    <div>Margin of safety<b>${pct(r.mos,1)}</b></div><div>Quality<b>${r.q==null?"—":(r.q*100).toFixed(0)+"%"}</b></div></div>
    ${r.rule?`<div class="kv"><div>Rule fired<b>${esc(r.rule)}</b></div><div>Business type<b>${esc(r.btype||"—")}</b></div><div>Value range<b>${r.vlo!=null?rs(r.vlo)+" – "+rs(r.vhi):"—"}</b></div><div>Data confidence<b>${esc(r.conf)} (${r.dqs??"—"}/100)</b></div></div>
    ${r.line?`<div class="note"><b>Growth the price assumes:</b> ${esc(r.line)}${r.ipct!=null?` (${r.ipct}th percentile of its growth range)`:""}</div>`:""}
    ${(r.dqf||[]).length?`<div class="note"><b>Failed data checks:</b><br>${r.dqf.map(esc).join("<br>")}</div>`:""}`:""}
    <div class="note">${esc(r.why)}<br>${r.fv!=null?`Data: ${esc(r.src)} annual results to ${esc(r.per)} · ${esc(r.tier||"default")} tier, discount rate ${r.rate!=null?(r.rate*100).toFixed(1)+"%":"—"} · base growth ${pct(r.bg,1)} · growth the price implies ${pct(r.impl,1)} · `:""}model ${esc(r.mv)}<br>Rated ${esc(r.at)} · confidence ${esc(r.conf)} · <a href="company.html?s=${encodeURIComponent(c.s)}" target="_blank">full report</a></div>`
    :`<div class="note">Not valued: ${esc(c.need)}</div>`;
  const srcNote=r&&r.src==="Yahoo"?`<div class="note">Valued from <b>Yahoo</b> annual results because the imported NSE files hold no recent annual results for this company (${c.yrs} annual period(s) from NSE). Import the 31-Mar results CSV and it switches to official NSE data automatically.</div>`:"";
  p.innerHTML=`<button class="btn x" onclick="document.getElementById('panel').classList.remove('open')">Close ✕</button>
  <h2>${esc(c.n)} <span class="mu">${esc(c.s)}</span></h2><div class="mu">${esc(c.b)} · ${esc(c.f)} · ${c.yrs} annual period(s) · ${c.bsn} balance sheet(s)</div>
  ${c.st&&c.st!=="OK"?`<div class="banner" style="background:#fdf3e3;border-color:#f1d29b;color:#7a4a05"><b>${esc(c.st)}</b><br>${(c.why||[]).map(esc).join("<br>")}</div>`:""}
  ${(c.fl||[]).length?`<h4>Flags</h4><ul>${c.fl.map(x=>`<li>⚑ ${esc(x)}</li>`).join("")}</ul>`:""}
  ${(c.fm||[]).length?`<div class="note">Formerly: ${c.fm.map(esc).join(", ")} (filings under old symbols merged)</div>`:""}
  <h4>Market</h4><div class="kv"><div>Price<b>${rs(c.px)}</b></div><div>Market cap<b>${cr(c.mcap)}</b></div><div>Traded / day<b>${cr(c.adtv)}</b></div>
   <div>P/E (TTM${c.ttm?" to "+esc(c.ttm):""})<b>${c.pe==null?"—":c.pe.toFixed(1)+"×"}</b></div><div>P/B<b>${c.pb==null?"—":c.pb.toFixed(2)+"×"}</b></div>
   <div>P/tangible book<b>${c.ptb==null?"—":c.ptb.toFixed(2)+"×"}</b></div><div>EV/EBIT<b>${c.eve==null?"—":c.eve.toFixed(1)+"×"}</b></div>
   <div>Piotroski<b>${c.fs==null?"—":c.fs+"/"+c.fsn}</b></div><div>Cash / profit<b>${c.ocf==null?"—":(c.ocf*100).toFixed(0)+"%"}</b></div></div>
  <div class="note">${c.sec?`Sector (Nifty industry): <b>${esc(c.sec)}</b>. `+Object.entries(c.vs||{}).map(([k,v])=>`${({pe:"P/E",pb:"P/B",ev_ebit:"EV/EBIT"})[k]} ${v[0]}× the sector median ${v[1]} (${v[2]} peers)`).join(" · "):"No sector: only the ~750 companies in the Nifty Total Market index have an industry, so multiples are not compared with peers."}${c.lender?" Lender: margin shown is pre-tax margin.":""}</div>
  <h4>Valuation</h4>${val}${srcNote}
  ${r&&r.qc&&r.qc.length?`<h4>Business quality: ${r.qc.filter(x=>x[1]===true).length}/${r.qc.filter(x=>x[1]!==null).length} Buffett checks passed${r.pf!=null?` · Piotroski ${r.pf}/${r.pfn}`:""}</h4>
   <div class="note" style="background:#fff;border:1px solid var(--line)">${meaning(r)}</div>
   <table><tr><th>Check</th><th class="num">Value</th><th>Rule</th><th>Result</th></tr>${r.qc.map(x=>`<tr><td>${esc(x[0])}</td><td class="num">${x[2]==null?"—":Math.abs(x[2])<5?(x[0].includes("Debt")||x[0].includes("coverage")||x[0].includes("CV")?x[2].toFixed(2):(x[2]*100).toFixed(1)+"%"):x[2].toFixed(1)}</td><td class="mu">${esc(x[3])}</td><td>${x[1]===true?'<span class="up">✓ pass</span>':x[1]===false?'<span class="dn">✗ fail</span>':'<span class="mu">n/a</span>'}</td></tr>`).join("")}</table>`:""}
  <h4>Trend: <span class="badge ${TCLS[c.v]}">${esc(c.v.toLowerCase())}</span> score ${c.sc>0?"+":""}${c.sc}</h4>
  <div class="mu" style="font-size:12px">Latest quarter compared with ${esc(c.cmp||"nothing (one period only)")}</div><ul class="sigs">${sig}</ul>
  <h4>Profit &amp; loss by period</h4><table><tr><th>Period</th><th class="num">Revenue</th><th class="num">Core profit</th><th class="num">One-offs</th><th class="num">Net profit</th><th class="num">Op. margin</th><th class="num">EPS</th></tr>${per}</table>
  <h4>Balance sheet</h4>${bs?`<table><tr><th>Date</th><th class="num">Assets</th><th class="num">Liabilities</th><th class="num">Equity</th><th class="num">Debt</th><th class="num">Cash</th><th class="num">L/A</th><th class="num">D/E</th><th class="num">Current</th></tr>${bs}</table>`:""}
  ${c.bsn<2?`<div class="note">${c.bsn?"One balance-sheet date loaded.":"No balance sheet loaded (Jun/Dec quarterly filings carry only the P&amp;L)."} Asset and liability direction needs two dates: import the Sep half-year and Mar annual results.</div>`:""}`;
  p.classList.add("open");
}
function csv(){
  const r=filtered(),h=["symbol","company","trend","score","latest","qtr_revenue_cr","revenue_change","core_profit_change","margin","margin_change_pp","liab_to_assets","debt_to_equity","rating","valuation","price","fair_value","margin_of_safety","why"];
  const q=v=>v==null?"":/[",\n]/.test(String(v))?`"${String(v).replace(/"/g,'""')}"`:v;
  const lines=[h.join(",")].concat(r.map(c=>[c.s,c.n,c.v,c.sc,c.lq,c.rev,c.revd,c.prd,c.m,c.md==null?null:(c.md*100).toFixed(2),c.la,c.de,rating(c),valn(c),c.r&&c.r.price,c.r&&c.r.fv,c.r&&c.r.mos,c.r?c.r.why:c.need].map(q).join(",")));
  const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([lines.join("\n")],{type:"text/csv"}));a.download="investbot-filtered.csv";a.click();
}
function bind(){
  const ids=["q","fmt","minrev","sort"],chk=["prof","hasbs","rated","okonly"];
  ids.forEach(i=>{const e=document.getElementById(i);e.value=st[i];e.oninput=()=>{st[i]=e.value;st.shown=150;save();render()}});
  chk.forEach(i=>{const e=document.getElementById(i);e.checked=st[i];e.onchange=()=>{st[i]=e.checked;st.shown=150;save();render()}});
  document.getElementById("dir").onclick=()=>{st.dir*=-1;save();render()};
  document.getElementById("more").onclick=()=>{st.shown+=300;render()};
  document.getElementById("csv").onclick=csv;
  document.getElementById("reset").onclick=()=>{localStorage.removeItem(KEY);location.reload()};
  document.querySelectorAll("th[data-k]").forEach(th=>th.onclick=()=>{const k=th.dataset.k;st.dir=st.sort===k?-st.dir:-1;st.sort=k;
    document.getElementById("sort").value=[...document.getElementById("sort").options].some(o=>o.value===k)?k:st.sort;save();render()});
  document.addEventListener("keydown",e=>{if(e.key==="Escape")document.getElementById("panel").classList.remove("open")});
  document.getElementById("foot").innerHTML=`Trend: latest quarter vs the same quarter last year when loaded, otherwise vs the earlier quarters of the same year. Core profit = pre-tax profit before one-off items. Score: +1 per improving signal, −1 per worsening, −2 red flag (loss swing, negative equity).
  Valuation: owner-earnings DCF (3+ years of annual results) or zero-growth earnings-power value (provisional, 1–2 years); statements older than ${D.max_age} days are not valued.
  ${D.failed.length?`<br>${D.failed.length} compan(ies) could not be read: ${esc(D.failed.slice(0,5).join("; "))}`:""}<br>Model-generated research for personal use, not investment advice.`;
}
function shortlist(){
  const el=document.getElementById("short");
  el.innerHTML=Object.entries(PRESETS).map(([k,p])=>{const list=C.filter(p.f).sort((a,b)=>p.k(a)-p.k(b));
    return `<div class="sl"><h3>${p.t} <span class="mu">(${list.length})</span></h3><p>${p.d}</p>
    <ol>${list.slice(0,8).map(c=>`<li data-s="${esc(c.s)}"><b>${esc(c.s)}</b> <span class="mu">${esc(c.n.slice(0,26))}</span> · ${rs(c.r.price)} vs fair ${rs(c.r.fv)} <span class="${(c.r.mos??0)>0?"up":"dn"}">(${pct(c.r.mos)})</span></li>`).join("")||"<li class='mu'>none yet</li>"}</ol>
    <button class="btn" data-p="${k}">${st.preset===k?"✓ showing all in table":"Show all in table"}</button></div>`}).join("");
  el.querySelectorAll("li[data-s]").forEach(li=>li.onclick=()=>detail(li.dataset.s));
  el.querySelectorAll("button[data-p]").forEach(b=>b.onclick=()=>{st.preset=st.preset===b.dataset.p?"":b.dataset.p;st.shown=150;save();shortlist();render();
    document.querySelector("table").scrollIntoView({behavior:"smooth"})});
}
function banner(){
  const nv=C.filter(c=>!c.r||!c.r.st||c.r.st==="UNKNOWN").length;
  const noAnnual=c=>(c.need&&c.need.startsWith("Needs annual"))||(c.r&&c.r.sig==="NO SIGNAL"&&/full-year|annual statement|days old/i.test(c.r.why||""));
  const q=C.filter(noAnnual).length, latestFY=D.periods.filter(p=>/Fourth|Annual/.test(p.relating_to||"")&&p.companies>50).map(p=>p.period_ended).sort().pop();
  const cb=D.calibration; let html="";
  const fr=D.fresh;
  if(fr&&fr.stale==="True") html+=`<div class="banner" style="background:#fdeceb;border-color:#f5c2bd;color:#7a271a"><b>Stale data:</b> most companies' latest results are for the quarter ended <b>${esc(fr.latest)}</b>, but results up to <b>${esc(fr.due)}</b> are already due (${esc(fr.quarters_behind)} quarter(s) behind). Trends describe the business as it was then, while prices are today's. Import the newer results before acting.</div>`;
  if(cb) html+=`<div class="banner" style="${cb.ok?"":"background:#fdeceb;border-color:#f5c2bd;color:#7a271a"}"><b>Model check (${esc(cb.index)}, model ${esc(cb.model_version)}, ${esc(cb.run_at)}):</b> ${Object.entries(cb.counts).map(([k,v])=>`${esc(k)} ${v}`).join(" · ")} of ${cb.total}. ${cb.ok?"Rating distribution looks plausible.":"WARNING: "+cb.problems.map(esc).join("; ")}</div>`;
  if(nv>C.length/2) html+=`<div class="banner"><b>Why most companies show no valuation:</b> a fair value needs a full-year P&amp;L, balance sheet and cash flow.
   ${q.toLocaleString()} of ${C.length.toLocaleString()} companies have no <b>recent</b> annual results loaded${latestFY?` (latest annual results in your files: <b>${esc(latestFY)}</b>; statements older than ${D.max_age} days are not valued against today's price)`:" (only quarterly filings, which carry the P&amp;L only)"}, so they show a <b>trend</b> but no undervalued/overvalued call.
   Import the latest <b>31-Mar</b> annual results (for 2025 onward: NSE <i>Integrated Filing → Financials</i>) and run “Rate all”.</div>`;
  document.getElementById("banner").innerHTML=html;
}
if(!window.__IB_DATA__)document.getElementById("banner").innerHTML=`<div class="banner">Data file <b>${DATA_JS}</b> not found next to this page: run <code>investbot dashboard</code>.</div>`;
header();tiles();banner();shortlist();bind();render();startLive();
</script></body></html>"""
