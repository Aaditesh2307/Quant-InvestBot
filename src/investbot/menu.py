"""Interactive menu: run `investbot` with no arguments. Every option maps to a normal CLI command,
so anything done here can also be scripted."""
from __future__ import annotations

import argparse
import sqlite3
import subprocess
import sys
from pathlib import Path

from .config import PROJECT_ROOT, load_settings

INBOX_DIRS = [PROJECT_ROOT, PROJECT_ROOT / "data" / "inbox", Path.home() / "Downloads"]

MENU = """
========================  investbot  ========================
  U  DAILY UPDATE                       (new CSVs only -> re-rate changed companies -> dashboard)
  1  Import NSE results CSV(s)          (download XBRL + parse)
  D  Open dashboard                     (trend + valuation for every company, with filters)
  2  Rate ALL companies                 (BUY/HOLD/SELL for everything in the database)
  T  Trends: how companies are moving  (all filings: profit, margins, assets vs liabilities)
  3  Rate specific companies
  4  Rate my watchlist                  (config/watchlist.txt)
  5  Data coverage for a company        (which fields NSE gave)
  6  Rating history for a company
  7  Open latest ratings report         (browser)
  8  Show model assumptions
  9  What should I download from NSE?
  0  Exit
=============================================================="""

HELP_DOWNLOAD = """
What to download (nseindia.com > Companies > Corporate Filings > Financial Results > Download CSV):

  * Filter by PERIOD ENDED, one export per year:
      31-Mar-2026, 31-Mar-2025, 31-Mar-2024 ... back to 31-Mar-2017   (March year-end companies)
      31-Dec-2025, 31-Dec-2024 ...                                    (December year-end companies)
    Each export lists every company's results for that period. The 4th-quarter / annual filings in it
    carry the full-year P&L, balance sheet and cash flow; that is what the valuation needs.
  * 3+ years per company gives a full rating; 1-2 years gives a PROVISIONAL rating.
  * A "date range" export lists filings by PUBLICATION date (mostly late filings), not a year of results.
  * Put the CSVs in this project folder (or data/inbox/ or ~/Downloads) and choose option 1.
"""


def _ask(prompt: str, default: str | None = None) -> str:
    try:
        v = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        return default or ""
    return v or (default or "")


def _choose_source() -> tuple[str, str]:
    print("  Fundamentals source:  1 NSE XBRL filings (official)   2 manual JSON")
    f = {"1": "nse", "2": "manual"}.get(_ask("  Choose", "1"), "nse")
    return f, ("manual" if f == "manual" else "nse")


def _run_args(fundamentals: str, price: str, verbose=False) -> argparse.Namespace:
    return argparse.Namespace(exchange="NSE", db=None, fundamentals=fundamentals, price_source=price, settings=None,
                              mos=None, discount_rate=None, terminal_growth=None, refresh=False,
                              out=str(PROJECT_ROOT / "reports"), verbose=verbose)


ANNUAL_SQL = """SELECT DISTINCT symbol FROM xbrl_facts WHERE dimensional=0 AND element IN
 ('RevenueFromOperations','Income') AND start_date IS NOT NULL
 AND julianday(end_date) - julianday(start_date) BETWEEN 349 AND 379"""


def _nse_symbols(min_annual_only: bool = False) -> list[str]:
    db = PROJECT_ROOT / "data" / "investbot.db"
    if not db.exists():
        return []
    conn = sqlite3.connect(db)
    try:
        if not min_annual_only:
            from .nse import universe
            return universe.symbols(conn)
        rows = conn.execute(ANNUAL_SQL).fetchall()
    except sqlite3.OperationalError:
        return []
    return sorted(r[0] for r in rows)


def import_csvs() -> None:
    from .cli import cmd_nse_ingest, find_new_csvs
    from .storage import Store
    new, done = find_new_csvs(Store())
    found = new + done
    if not found:
        print("  No CSV found in the project folder, data/inbox/ or ~/Downloads.")
        return
    for i, p in enumerate(found, 1):
        print(f"  {i:>2}  {p}{'   (already imported)' if p in done else '   NEW'}")
    pick = _ask("  Which? numbers separated by commas, 'n' = new only, 'a' = all", "n")
    chosen = (new if pick.lower() == "n" else found if pick.lower() == "a" else
              [found[int(x) - 1] for x in pick.split(",") if x.strip().isdigit() and 0 < int(x) <= len(found)])
    if not chosen:
        print("  Nothing new to import.")
        return
    cmd_nse_ingest(argparse.Namespace(csv=[str(p) for p in chosen], db=None, limit=None, delay=1.0,
                                      cache=str(PROJECT_ROOT / "data" / "xbrl"), exchange="NSE"))


def rate(symbols: list[str], fundamentals="nse", price="nse") -> None:
    from .cli import run_symbols
    if not symbols:
        print("  Nothing to rate.")
        return
    a = _run_args(fundamentals, price)
    a.skip_fresh = len(symbols) > 100   # big batches resume instead of starting over
    run_symbols(symbols, a)


def open_latest() -> None:
    reports = sorted((PROJECT_ROOT / "reports").glob("*/SUMMARY.html"))
    if not reports:
        print("  No reports yet.")
        return
    print(f"  {reports[-1]}")
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.run([opener, str(reports[-1])], check=False)


def show_assumptions() -> None:
    s = load_settings()
    for section, vals in s.items():
        if isinstance(vals, dict):
            print(f"  [{section}]")
            for k, v in vals.items():
                print(f"    {k:<32} {v}")
    print("  Edit config/settings.toml to change them.")


def main() -> int:
    from .cli import cmd_history, cmd_nse_coverage, read_watchlist
    while True:
        print(MENU)
        c = _ask("Choose")
        try:
            if c == "1":
                import_csvs()
            elif c == "2":
                from .cli import all_symbols
                from .storage import Store
                syms = all_symbols(Store())
                print(f"  Rating {len(syms)} companies from imported NSE filings + NSE bhavcopy prices (local, ~1 min).")
                rate(syms, "nse", "nse")
            elif c.lower() == "u":
                from .cli import cmd_daily
                cmd_daily(argparse.Namespace(csv=[], db=None, exchange="NSE", delay=1.0, no_prices=False,
                                             out=str(PROJECT_ROOT / "reports")))
            elif c.lower() == "d":
                from .cli import cmd_dashboard
                print("  Live dashboard at http://127.0.0.1:8765 (opens in your browser). Ctrl-C returns to the menu.")
                cmd_dashboard(argparse.Namespace(db=None, exchange="NSE", open=False, serve=True, port=8765, interval=5.0))
            elif c.lower() == "t":
                from .cli import cmd_trends
                sym = _ask("  Symbol for a detailed view (Enter = all companies)")
                cmd_trends(argparse.Namespace(symbols=[sym] if sym else [], db=None, exchange="NSE", top=25, all=False,
                                              out=str(PROJECT_ROOT / "reports")))
            elif c == "3":
                syms = [s for s in _ask("  Symbols (e.g. TCS, INFY)").replace(",", " ").split() if s]
                f, p = _choose_source()
                rate(syms, f, p)
            elif c == "4":
                f, p = _choose_source()
                rate(read_watchlist(str(PROJECT_ROOT / "config" / "watchlist.txt")), f, p)
            elif c == "5":
                sym = _ask("  Symbol")
                if sym:
                    cmd_nse_coverage(argparse.Namespace(symbol=sym, db=None, exchange="NSE"))
            elif c == "6":
                sym = _ask("  Symbol")
                if sym:
                    cmd_history(argparse.Namespace(symbol=sym, db=None, exchange="NSE", limit=30))
            elif c == "7":
                open_latest()
            elif c == "8":
                show_assumptions()
            elif c == "9":
                print(HELP_DOWNLOAD)
            elif c in ("0", "q", "exit", ""):
                return 0
            else:
                print("  Unknown option.")
        except KeyboardInterrupt:
            print("\n  (cancelled)")
