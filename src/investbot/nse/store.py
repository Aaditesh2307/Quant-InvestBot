"""Filing registry + raw facts, in the same SQLite file as runs. Raw XML is kept on disk for audit."""
from __future__ import annotations

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS nse_filings (
    xbrl_url TEXT PRIMARY KEY, company_name TEXT, symbol TEXT, fmt TEXT, consolidated INTEGER, audited INTEGER,
    period TEXT, period_ended TEXT, relating_to TEXT, received TEXT, disseminated TEXT,
    status TEXT DEFAULT 'pending', error TEXT, local_path TEXT, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS nse_missing_files (
    company_name TEXT, consolidated INTEGER, period_ended TEXT, relating_to TEXT,
    PRIMARY KEY (company_name, consolidated, period_ended, relating_to));
CREATE TABLE IF NOT EXISTS xbrl_facts (
    xbrl_url TEXT, symbol TEXT, element TEXT, start_date TEXT, end_date TEXT, instant INTEGER,
    value REAL, text TEXT, dimensional INTEGER);
CREATE INDEX IF NOT EXISTS xbrl_facts_url ON xbrl_facts(xbrl_url);
CREATE INDEX IF NOT EXISTS xbrl_facts_symbol ON xbrl_facts(symbol, element);
CREATE INDEX IF NOT EXISTS nse_filings_symbol ON nse_filings(symbol);
-- mark_redundant() looks up every pending filing by company + period: without this index that is a full
-- table scan per filing (31k new filings x 60k rows stalled the Integrated Filing import with no output)
CREATE INDEX IF NOT EXISTS nse_filings_company ON nse_filings(company_name, period_ended, relating_to, consolidated);
CREATE TABLE IF NOT EXISTS imported_csvs (
    sha256 TEXT PRIMARY KEY, path TEXT, rows INTEGER, new_filings INTEGER, imported_at TEXT);
"""


def file_hash(path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def csv_already_imported(conn, path) -> bool:
    return conn.execute("SELECT 1 FROM imported_csvs WHERE sha256=?", (file_hash(path),)).fetchone() is not None


def mark_csv_imported(conn, path, rows: int, new: int, when: str) -> None:
    conn.execute("INSERT OR REPLACE INTO imported_csvs VALUES (?,?,?,?,?)", (file_hash(path), str(path), rows, new, when))
    conn.commit()


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def register(conn, rows) -> tuple[int, int]:
    """Insert new filings (idempotent). Returns (new_with_file, listed_without_file)."""
    new = missing = 0
    for r in rows:
        if not r.xbrl_url:
            conn.execute("INSERT OR IGNORE INTO nse_missing_files VALUES (?,?,?,?)",
                         (r.company_name, int(r.consolidated), r.period_ended, r.relating_to))
            missing += 1
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO nse_filings (xbrl_url, company_name, fmt, consolidated, audited, period, period_ended,"
            " relating_to, received, disseminated) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (r.xbrl_url, r.company_name, r.fmt, int(r.consolidated), int(r.audited), r.period, r.period_ended,
             r.relating_to, r.received, r.disseminated))
        new += cur.rowcount
    conn.commit()
    return new, missing


def mark_redundant(conn) -> int:
    """Pending filings the model will never read are marked 'skipped' (kept in the registry, not downloaded):
    * a standalone filing when a consolidated filing exists for the same company + period (one basis is used,
      consolidated preferred);
    * an earlier version of a filing that was later re-filed (latest disseminated wins).
    Verified on the Apr-2023..Dec-2026 export: 24,430 new filings -> 13,964 needed."""
    cur = conn.execute("""
        UPDATE nse_filings SET status='skipped', error='standalone: consolidated filing exists for this period'
        WHERE status='pending' AND consolidated=0 AND EXISTS (
            SELECT 1 FROM nse_filings c WHERE c.company_name=nse_filings.company_name AND c.consolidated=1
            AND c.period_ended=nse_filings.period_ended AND c.relating_to=nse_filings.relating_to)""")
    n = cur.rowcount
    cur = conn.execute("""
        UPDATE nse_filings SET status='skipped', error='superseded by a later filing for the same period'
        WHERE status='pending' AND EXISTS (
            SELECT 1 FROM nse_filings l WHERE l.company_name=nse_filings.company_name
            AND l.consolidated=nse_filings.consolidated AND l.period_ended=nse_filings.period_ended
            AND l.relating_to=nse_filings.relating_to AND l.xbrl_url<>nse_filings.xbrl_url
            AND coalesce(l.disseminated,'') > coalesce(nse_filings.disseminated,''))""")
    conn.commit()
    return n + cur.rowcount


def save_parsed(conn, url, parsed, local_path, fetched_at) -> None:
    conn.execute("DELETE FROM xbrl_facts WHERE xbrl_url=?", (url,))
    sym = (parsed.symbol or "").upper() or None
    conn.executemany("INSERT INTO xbrl_facts VALUES (?,?,?,?,?,?,?,?,?)",
                     [(url, sym, f.element, f.start, f.end, int(f.instant), f.value, f.text, int(f.dimensional))
                      for f in parsed.facts])
    conn.execute("UPDATE nse_filings SET status='ok', error=NULL, symbol=?, local_path=?, fetched_at=? WHERE xbrl_url=?",
                 (sym, str(local_path), fetched_at, url))
    conn.commit()


def mark_error(conn, url, msg) -> None:
    conn.execute("UPDATE nse_filings SET status='error', error=? WHERE xbrl_url=?", (msg[:500], url))
    conn.commit()
