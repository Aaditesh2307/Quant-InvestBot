"""Golden test fixtures: freeze each golden company's filings, reference rows, prices and the base-rate table, so the
golden tests give the same answer every run however the live database grows.

    investbot golden-freeze          rewrite tests/golden/fixtures.json.gz from the current database

Refreeze only on purpose (new golden company, or a deliberate data correction), then re-check every expectation."""
from __future__ import annotations

import csv
import gzip
import io
import json
import sqlite3
from datetime import date
from pathlib import Path

from ..config import PROJECT_ROOT

GOLDEN = ["ACCELYA", "COALINDIA", "GROWW", "PFC", "WEBELSOLAR", "TEGA", "PATELENG", "JINDRILL", "HDFC", "IWEL",
          "WELSPUNIND", "WELSPUNLIV"]
FIXTURE = PROJECT_ROOT / "tests" / "golden" / "fixtures.json.gz"
FROZEN_TODAY = "2026-12-07"
REF_FILES = ("EQUITY_L.csv", "symbolchange.csv", "ind_niftytotalmarket_list.csv")


def freeze(conn: sqlite3.Connection, symbols: list[str] = GOLDEN, path: Path = FIXTURE) -> Path:
    from ..nse import universe
    from . import engine, growth
    conn.row_factory = sqlite3.Row
    syms = set()
    for s in symbols:
        c = universe.resolve(conn, s)
        syms |= set(c.aliases if c else [s]) | ({c.symbol} if c else set())
    q = ",".join("?" * len(syms))
    filings = [{**dict(r), "local_path": None}      # no machine paths in a committed fixture
               for r in conn.execute(f"SELECT * FROM nse_filings WHERE symbol IN ({q})", tuple(syms))]
    urls = [f["xbrl_url"] for f in filings if f["status"] == "ok"]
    facts = []
    for i in range(0, len(urls), 500):
        part = urls[i:i + 500]
        facts += [list(r) for r in conn.execute(
            f"SELECT xbrl_url, symbol, element, start_date, end_date, instant, value, text, dimensional FROM xbrl_facts "
            f"WHERE xbrl_url IN ({','.join('?' * len(part))}) AND (dimensional=0 OR element IN ('OpinionOfAuditors',"
            f"'TypeOfAuditQualification'))", part)]
    ref = {}
    for name in REF_FILES:
        rows = universe._rows(name)
        keep = [r for r in rows if {r.get("SYMBOL", "").upper(), r.get("Symbol", "").upper(), r.get("OLD SYMBOL", "").upper(),
                                    r.get("NEW SYMBOL", "").upper()} & syms]
        if name == "ind_niftytotalmarket_list.csv":
            keep = keep or rows[:1]
        ref[name] = keep
    act = engine.activity()
    acts = {k: {**v, "last_date": v["last_date"].isoformat()} for k, v in act.items() if k in syms}
    win = act.get("__window__") or {}
    acts["__window__"] = {"files": win.get("files"), "newest": win["newest"].isoformat() if win.get("newest") else None}
    br = growth.base_rates(conn)
    br_json = {**br, "cells": {f"{a},{b}": v for (a, b), v in br["cells"].items()}, "size": {str(k): v for k, v in br["size"].items()}}
    data = {"today": FROZEN_TODAY, "symbols": sorted(symbols), "filings": filings, "facts": facts, "ref": ref,
            "activity": acts, "base_rates": br_json}
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as fh:
        json.dump(data, fh)
    return path


def load(ref_dir: Path, path: Path = FIXTURE):
    """(sqlite connection with the frozen filings, activity dict, today). Writes the reference CSVs to ref_dir and
    installs the frozen base rates; the caller points universe.REF at ref_dir."""
    from ..nse import store
    from . import growth
    with gzip.open(path, "rt") as fh:
        data = json.load(fh)
    conn = sqlite3.connect(":memory:")
    store.init(conn)
    cols = list(data["filings"][0])
    conn.executemany(f"INSERT INTO nse_filings ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                     [tuple(f[c] for c in cols) for f in data["filings"]])
    conn.executemany("INSERT INTO xbrl_facts VALUES (?,?,?,?,?,?,?,?,?)", data["facts"])
    conn.commit()
    ref_dir.mkdir(parents=True, exist_ok=True)
    for name, rows in data["ref"].items():
        if not rows:
            continue
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
        (ref_dir / name).write_text(buf.getvalue())
    act = {}
    for k, v in data["activity"].items():
        if k == "__window__":
            act[k] = {"files": v["files"], "newest": date.fromisoformat(v["newest"]) if v["newest"] else None}
        else:
            act[k] = {**v, "last_date": date.fromisoformat(v["last_date"])}
    br = data["base_rates"]
    br["cells"] = {tuple(int(x) for x in k.split(",")): v for k, v in br["cells"].items()}
    br["size"] = {int(k): v for k, v in br["size"].items()}
    growth._cache.clear()
    growth._cache["now"] = br
    return conn, act, date.fromisoformat(data["today"])
