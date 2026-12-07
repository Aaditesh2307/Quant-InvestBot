"""Which company each NSE symbol belongs to, and whether it is still listed.

Filings are keyed by the NSE symbol at the time of filing, so a company that changed its symbol shows up twice
(verified: WELSPUNIND/WELSPUNLIV, CENTURYTEX/ABREL, VHLTD/VICEROY, SICAL/SICALLOG, DIACABS/DIAPOWER; AMIORG has
filings only under the old symbol and now trades as ACUTAAS). Two sources tie symbols together:
  * NSE's symbol-change list (nsearchives .../content/equities/symbolchange.csv): old -> new with a date;
  * the BSE scrip code inside every XBRL filing, which does not change when a company renames
    (verified: VHLTD and VICEROY both file scrip code 523796).
Each group becomes one company, shown under its current symbol (the one in NSE's equity list, EQUITY_L.csv),
with every alias's filings loaded together. A company with no listed member (merged into another company,
delisted, suspended) is marked unlisted, e.g. HDFC (merged into HDFC Bank) and IWEL (merged into Inox Wind)."""
from __future__ import annotations

import csv
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..config import PROJECT_ROOT

REF = PROJECT_ROOT / "data" / "reference"
URLS = {"symbolchange.csv": "https://nsearchives.nseindia.com/content/equities/symbolchange.csv",
        "EQUITY_L.csv": "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
        # industry for the ~750 largest companies (Nifty 500 + Microcap 250): NSE's results files carry no sector
        "ind_niftytotalmarket_list.csv": "https://nsearchives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv"}
MAX_AGE_S = 24 * 3600


@dataclass
class Company:
    symbol: str                      # current symbol (display + key)
    aliases: list[str]               # every symbol its filings were made under (includes symbol if it has filings)
    listed: bool                     # in NSE's current equity list
    isin: str | None = None
    formerly: list[str] = field(default_factory=list)


def refresh_reference(force: bool = False, quiet: bool = True) -> None:
    """Download NSE's symbol-change list and equity master at most once a day (kept in data/reference/)."""
    from .fetch import FetchError, fetch
    REF.mkdir(parents=True, exist_ok=True)
    for name, url in URLS.items():
        p = REF / name
        if p.exists() and not force and time.time() - p.stat().st_mtime < MAX_AGE_S:
            continue
        tmp_dir = REF / ".new"
        try:
            got = fetch(url, tmp_dir, delay=0.3, retries=1, expect="csv")
            got.replace(p)
        except FetchError as e:
            if not quiet:
                print(f"(could not refresh {name}: {e}; using {'cached copy' if p.exists() else 'none'})")


def _rows(name: str) -> list[dict]:
    p = REF / name
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8-sig", errors="replace") as fh:
        return [{(k or "").strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(fh)]


def renames() -> list[tuple[str, str, str]]:
    out = []
    for r in _rows("symbolchange.csv"):
        old, new = r.get("OLD SYMBOL", "").upper(), r.get("NEW SYMBOL", "").upper()
        if old and new and old != new:
            try:
                d = datetime.strptime(r.get("EFFECTIVE DATE", ""), "%d-%b-%Y").date().isoformat()
            except ValueError:
                d = ""
            out.append((old, new, d))
    return out


def listed_equities() -> dict[str, str]:
    """Current NSE equity list: symbol -> ISIN (empty dict if the file is unavailable)."""
    out = {}
    for r in _rows("EQUITY_L.csv"):
        s = r.get("SYMBOL", "").upper()
        if s:
            out[s] = r.get("ISIN NUMBER", "")
    return out


# Nifty industry -> the valuation model's cyclical buckets (commodity / regulated earnings: no quality-tier floor)
CYCLICAL = {"Oil Gas & Consumable Fuels": "energy", "Metals & Mining": "basic materials", "Power": "utilities",
            "Construction Materials": "basic materials"}


def industries() -> dict[str, str]:
    """symbol and ISIN -> Nifty industry (empty if the list is unavailable)."""
    out = {}
    for r in _rows("ind_niftytotalmarket_list.csv"):
        ind = r.get("Industry", "")
        if ind:
            out[r.get("Symbol", "").upper()] = ind
            out[r.get("ISIN Code", "")] = ind
    return out


def industry(company: "Company | None", symbol: str) -> str | None:
    ind = industries()
    for k in ([company.symbol, company.isin, *company.aliases] if company else []) + [symbol.upper()]:
        if k and k in ind:
            return ind[k]
    return None


class _DSU:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


_cache: dict = {}


def companies(conn: sqlite3.Connection) -> dict[str, Company]:
    """symbol (current) -> Company, for every company with parsed filings. Cached per database state."""
    key = (id(conn), conn.execute("SELECT COUNT(*), MAX(fetched_at) FROM nse_filings WHERE status='ok'").fetchone(),
           tuple((REF / n).stat().st_mtime if (REF / n).exists() else 0 for n in URLS))
    if _cache.get("key") == key:
        return _cache["val"]
    filed = {r[0]: r[1] or "" for r in conn.execute(
        "SELECT symbol, MAX(period_ended) FROM nse_filings WHERE status='ok' AND symbol IS NOT NULL GROUP BY symbol")}
    dsu = _DSU()
    for s in filed:
        dsu.find(s)
    # 1. BSE scrip code: identical across renames. Only trusted when (a) a symbol filed the code consistently
    # (in at least 2 filings and most of its filings: a single typo must not merge two companies, verified
    # STAR/PALREDTEC) and (b) the code belongs to at most 3 symbols (many SME filings carry a placeholder code
    # shared by ~100 unrelated companies, verified).
    n_filings = {r[0]: r[1] for r in conn.execute(
        "SELECT symbol, COUNT(*) FROM nse_filings WHERE status='ok' AND symbol IS NOT NULL GROUP BY symbol")}
    per = {}
    for sym, code, n in conn.execute(
            "SELECT f.symbol, x.text, COUNT(DISTINCT f.xbrl_url) FROM xbrl_facts x JOIN nse_filings f ON f.xbrl_url = x.xbrl_url "
            "WHERE x.element='ScripCode' AND f.status='ok' AND f.symbol IS NOT NULL GROUP BY f.symbol, x.text"):
        code = (code or "").strip()
        placeholder = len(set(code)) == 1 or code in ("123456", "654321", "012345")   # 999999, 000000: not a real code
        if code.isdigit() and not placeholder and n >= 2 and n >= 0.5 * n_filings.get(sym, 1):
            per.setdefault(code, set()).add(sym)
    for code, syms in per.items():
        if 2 <= len(syms) <= 3:
            first, *rest = sorted(syms)
            for o in rest:
                dsu.union(first, o)
    # 2. NSE symbol changes (also brings in the new symbol when no filing was made under it yet)
    for old, new, _ in renames():
        if old in filed or new in filed or old in dsu.p or new in dsu.p:
            dsu.union(old, new)
    eq = listed_equities()
    groups: dict[str, list[str]] = {}
    for s in list(dsu.p):
        groups.setdefault(dsu.find(s), []).append(s)
    out = {}
    for members in groups.values():
        with_filings = [m for m in members if m in filed]
        if not with_filings:
            continue
        live = [m for m in members if m in eq]
        if live:   # several listed members is unusual: prefer the one with the newest filing, else any
            cur = max(live, key=lambda m: (filed.get(m, ""), m))
        else:
            cur = max(with_filings, key=lambda m: (filed[m], m))
        out[cur] = Company(cur, sorted(with_filings), bool(live) if eq else True, eq.get(cur) or None,
                           sorted(m for m in with_filings if m != cur))
    _cache.update(key=key, val=out)
    return out


def resolve(conn: sqlite3.Connection, symbol: str) -> Company | None:
    """The company for any of its symbols (old or new)."""
    s = symbol.upper()
    cs = companies(conn)
    if s in cs:
        return cs[s]
    for c in cs.values():
        if s in c.aliases:
            return c
    return None


def symbols(conn: sqlite3.Connection) -> list[str]:
    return sorted(companies(conn))
