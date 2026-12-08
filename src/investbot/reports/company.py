"""One dynamic company page instead of a file per company per run.

`investbot dashboard --serve` answers /api/company/<SYMBOL> with the report built on request from the latest rating
in the database (and the trend from the latest filings), and reports/company.html?s=<SYMBOL> renders it. Nothing is
written per company, so the page always shows the current numbers."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path


def _symbols(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM runs WHERE exchange='NSE' ORDER BY symbol")]


def payload(db_path: Path, sym: str) -> tuple[int, dict]:
    """(HTTP status, JSON body) for one company: rating report blocks, trend blocks, past ratings."""
    from ..nse import series, universe
    from .render import build_blocks
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        sym = sym.strip().upper()
        try:
            c = universe.resolve(conn, sym)       # old symbols open the renamed company
        except sqlite3.OperationalError:          # a ratings-only database (no NSE filings imported)
            c = None
        if c:
            sym = c.symbol
        rows = conn.execute("SELECT * FROM runs WHERE symbol=? AND exchange='NSE' ORDER BY run_at DESC, id DESC LIMIT 30",
                            (sym,)).fetchall()
        out = {"symbol": sym, "rating": None, "trend": None, "history": []}
        if rows:
            latest = json.loads(rows[0]["payload"])
            prev = {k: rows[1][k] for k in rows[1].keys() if k != "payload"} if len(rows) > 1 else None
            out["rating"] = [list(b) for b in build_blocks(latest, prev)]
            out["name"] = latest["company"].get("name")
            out["history"] = [[r["run_at"][:16].replace("T", " "), r["model_version"], r["signal"], r["status"], r["price"],
                               r["fair_value"], r["buy_below"], r["sell_above"], r["margin_of_safety"]] for r in rows]
        try:
            from ..analysis import trends
            from .trend_render import detail_blocks
            t = trends.build(series.load(conn, sym))
            out["trend"] = [list(b) for b in detail_blocks(t)]
            out["name"] = out.get("name") or t.name
        except Exception as e:                  # no filings imported: the rating part may still exist
            out["trend_error"] = str(e)
        if not rows and out["trend"] is None:
            return 404, {"error": f"{sym}: no rating and no filings in the database", "symbol": sym}
        return 200, out
    finally:
        conn.close()


def symbols(db_path: Path) -> list[str]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return _symbols(conn)
    finally:
        conn.close()


def write_page(dir_: Path) -> Path:
    from .render import CSS, SIGNAL_COLOR
    path = dir_ / "company.html"
    path.write_text(PAGE.replace("__CSS__", CSS).replace("__COLORS__", json.dumps(SIGNAL_COLOR)), encoding="utf-8")
    return path


PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Company</title><style>__CSS__
.bar{position:sticky;top:0;background:#fff;padding:10px 0;border-bottom:1px solid #ddd;display:flex;gap:8px;align-items:center;z-index:2}
.bar input{font:inherit;padding:5px 8px;width:220px}.bar a,.tab{color:#2b6cb0;text-decoration:none;cursor:pointer}
.tab{padding:4px 10px;border:1px solid #ddd;border-radius:4px;background:#f7f7f7}.tab.on{background:#2b6cb0;color:#fff;border-color:#2b6cb0}
.mu{color:#667085}.err{background:#fdf3e3;border:1px solid #f1d29b;padding:10px;margin-top:16px}
</style></head><body>
<div class="bar"><a href="dashboard.html">← Dashboard</a>
<form id="f"><input id="q" list="syms" placeholder="Symbol, e.g. TCS" autocomplete="off"><datalist id="syms"></datalist></form>
<span class="tab on" data-t="rating">Rating</span><span class="tab" data-t="trend">Trend</span><span class="tab" data-t="history">Past ratings</span>
<span id="st" class="mu"></span></div>
<div id="out"></div>
<script>
const COLORS=__COLORS__;let D=null,tab=localStorage.getItem("ib-company-tab")||"rating";
const esc=s=>String(s??"").replace(/[&<>"]/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[m]));
function inline(s){s=esc(s);s=s.split("**").map((p,i)=>i%2?`<b>${p}</b>`:p).join("");
  return s.startsWith("_")&&s.endsWith("_")?`<i>${s.slice(1,-1)}</i>`:s;}
function blocks(bs){return bs.map(b=>{const k=b[0];
  if(k==="h1")return`<h1>${esc(b[1])}</h1>`;if(k==="h2")return`<h2>${esc(b[1])}</h2>`;if(k==="p")return`<p>${inline(b[1])}</p>`;
  if(k==="signal")return`<p><span class="sig" style="background:${COLORS[b[1].split(":")[0]]||"#555"}">${esc(b[1])}</span><span class="meta">${esc(b[2])} · confidence ${esc(b[3])}</span></p>`;
  if(k==="list")return"<ul>"+b[1].map(i=>`<li>${inline(i)}</li>`).join("")+"</ul>";
  if(k==="table")return"<table><tr>"+b[1].map(h=>`<th>${esc(h)}</th>`).join("")+"</tr>"+b[2].map(r=>"<tr>"+r.map(c=>`<td>${esc(c)}</td>`).join("")+"</tr>").join("")+"</table>";
  return"";}).join("");}
const rs=x=>x==null?"—":"₹"+Number(x).toLocaleString("en-IN",{maximumFractionDigits:2}),pc=x=>x==null?"—":(x*100).toFixed(1)+"%";
function show(){
  document.querySelectorAll(".tab").forEach(t=>t.classList.toggle("on",t.dataset.t===tab));
  const o=document.getElementById("out");if(!D){return;}
  if(D.error){o.innerHTML=`<div class="err">${esc(D.error)}</div>`;return;}
  if(tab==="rating")o.innerHTML=D.rating?blocks(D.rating):`<div class="err">${esc(D.symbol)} has not been rated yet (run <code>investbot analyze ${esc(D.symbol)}</code>).</div>`;
  else if(tab==="trend")o.innerHTML=D.trend?blocks(D.trend):`<div class="err">No trend: ${esc(D.trend_error||"no filings")}</div>`;
  else o.innerHTML=`<h1>${esc(D.name||D.symbol)}: past ratings</h1><table><tr><th>Rated</th><th>Model</th><th>Rating</th><th>Valuation</th><th>Price</th><th>Fair value</th><th>Buy below</th><th>Sell above</th><th>MoS</th></tr>`+
    D.history.map(h=>`<tr><td>${esc(h[0])}</td><td>${esc(h[1])}</td><td>${esc(h[2])}</td><td>${esc(h[3])}</td><td>${rs(h[4])}</td><td>${rs(h[5])}</td><td>${rs(h[6])}</td><td>${rs(h[7])}</td><td>${pc(h[8])}</td></tr>`).join("")+"</table>";
}
async function load(sym,push){
  if(!sym)return;sym=sym.trim().toUpperCase();const st=document.getElementById("st");st.textContent="Loading "+sym+"…";
  if(push)history.pushState({s:sym},"","?s="+encodeURIComponent(sym));
  try{const r=await fetch("api/company/"+encodeURIComponent(sym),{cache:"no-store"});D=await r.json();
    document.title=(D.symbol||sym)+" — "+(D.name||"company");st.textContent=D.error?"":`${D.name||""} · built ${new Date().toLocaleTimeString()} from the database`;
  }catch(e){D={error:"This page needs the live server: run `investbot dashboard --serve` and open http://127.0.0.1:8765/company.html"};st.textContent="";}
  document.getElementById("q").value=D.symbol||sym;show();
}
document.getElementById("f").onsubmit=e=>{e.preventDefault();load(document.getElementById("q").value,true);};
document.querySelectorAll(".tab").forEach(t=>t.onclick=()=>{tab=t.dataset.t;localStorage.setItem("ib-company-tab",tab);show();});
window.onpopstate=()=>load(new URLSearchParams(location.search).get("s"),false);
fetch("api/symbols").then(r=>r.json()).then(s=>{document.getElementById("syms").innerHTML=s.map(x=>`<option value="${esc(x)}">`).join("");}).catch(()=>{});
const s0=new URLSearchParams(location.search).get("s");if(s0)load(s0,false);else{D={error:"Type a symbol above."};show();}
</script></body></html>"""
