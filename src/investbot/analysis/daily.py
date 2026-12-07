"""Daily price-driven work: prices change every day, fundamentals only when a company files.

  * sync_daily_prices: append each trading day's NSE bhavcopy (UDiFF, with ISIN) from 1 Oct 2026 onward
  * snapshot: today's rating of every valued company (signal, price, fair value, buy-below, sell-above) as a dated
    record: the paper-trading log, never overwritten
  * alerts: companies whose price crossed into the buy zone (<= buy-below) or the sell zone (>= sell-above)
    since the previous snapshot, plus BUY/SELL signal changes

Red-flag announcements (auditor resignations, defaults) would need NSE's corporate-announcements API, which is
not used here (its internal API is not accessed by this tool); the trend flags from filings (loss swing,
negative equity, acquisition) are the substitute."""
from __future__ import annotations

import sqlite3
from datetime import date

DAILY_FROM = date(2026, 10, 1)


def init(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS rating_snapshots (day TEXT, symbol TEXT, signal TEXT, status TEXT, price REAL,
        fair_value REAL, buy_below REAL, sell_above REAL, model_version TEXT, PRIMARY KEY (day, symbol));
    CREATE TABLE IF NOT EXISTS alerts (day TEXT, symbol TEXT, kind TEXT, price REAL, level REAL, note TEXT,
        PRIMARY KEY (day, symbol, kind));""")


def sync_daily_prices(conn: sqlite3.Connection, quiet: bool = False) -> tuple[str | None, int]:
    from .backtest import init_prices, sync_prices
    init_prices(conn)
    last = conn.execute("SELECT MAX(day) FROM bhav_days WHERE day >= ?", (DAILY_FROM.isoformat(),)).fetchone()[0]
    start = date.fromisoformat(last) if last else DAILY_FROM
    before = conn.execute("SELECT COUNT(*) FROM bhav_days").fetchone()[0]
    sync_prices(conn, start, date.today(), quiet=quiet)
    added = conn.execute("SELECT COUNT(*) FROM bhav_days").fetchone()[0] - before
    newest = conn.execute("SELECT MAX(day) FROM bhav_days WHERE status='ok'").fetchone()[0]
    return newest, added


def _latest_runs(conn):
    return conn.execute(
        "SELECT symbol, signal, status, price, fair_value, buy_below, sell_above, model_version FROM runs r "
        "WHERE id = (SELECT MAX(id) FROM runs WHERE symbol=r.symbol AND exchange='NSE')").fetchall()


def snapshot_and_alerts(conn: sqlite3.Connection, day: date | None = None) -> list[tuple]:
    """Record today's ratings, compare with the previous snapshot, store and return new alerts."""
    init(conn)
    d = (day or date.today()).isoformat()
    prev_day = conn.execute("SELECT MAX(day) FROM rating_snapshots WHERE day < ?", (d,)).fetchone()[0]
    prev = {r[0]: r for r in conn.execute("SELECT symbol, signal, price, buy_below, sell_above FROM rating_snapshots "
                                          "WHERE day=?", (prev_day,))} if prev_day else {}
    rows = _latest_runs(conn)
    conn.executemany("INSERT OR REPLACE INTO rating_snapshots VALUES (?,?,?,?,?,?,?,?,?)", [(d, *r) for r in rows])
    alerts = []
    for sym, sig, st, price, fv, bb, sa, mv in rows:
        if price is None:
            continue
        p = prev.get(sym)
        was_price = p[2] if p else None
        if bb and price <= bb and (was_price is None or was_price > (p[3] or bb)):
            alerts.append((d, sym, "entered buy zone", price, bb, f"price {price:,.2f} <= buy-below {bb:,.2f} ({sig})"))
        if sa and price >= sa and (was_price is None or was_price < (p[4] or sa)):
            alerts.append((d, sym, "entered sell zone", price, sa, f"price {price:,.2f} >= sell-above {sa:,.2f} ({sig})"))
        if p and p[1] != sig and sig in ("BUY", "SELL", "EXPENSIVE", "AVOID"):
            alerts.append((d, sym, f"now {sig}", price, fv, f"{p[1]} -> {sig}"))
    if not prev:      # first snapshot: everything "entered"; keep only real signals to avoid noise
        alerts = [a for a in alerts if a[2].startswith("now") or a[2] == "entered buy zone"]
    conn.executemany("INSERT OR REPLACE INTO alerts VALUES (?,?,?,?,?,?)", alerts)
    conn.commit()
    return alerts
