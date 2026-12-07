"""SQLite: one file, zero ops, enough for a single-user daily tool. Swap for Postgres only if this
ever becomes multi-user or the HFT phase needs a time-series store (that will be a separate system)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import PROJECT_ROOT
from ..models import CompanyFundamentals

SCHEMA = """
CREATE TABLE IF NOT EXISTS fundamentals_cache (
    symbol TEXT, exchange TEXT, source TEXT, fetched_at TEXT, latest_period TEXT, payload TEXT,
    PRIMARY KEY (symbol, exchange, source));
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_at TEXT, symbol TEXT, exchange TEXT, price REAL,
    price_source TEXT, signal TEXT, status TEXT, confidence TEXT, fair_value REAL, buy_below REAL,
    sell_above REAL, margin_of_safety REAL, quality_score REAL, model_version TEXT,
    latest_period TEXT, report_path TEXT, payload TEXT);
CREATE INDEX IF NOT EXISTS runs_symbol ON runs(symbol, exchange, run_at);
"""


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else PROJECT_ROOT / "data" / "investbot.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # timeout + WAL: parallel rating workers each hold a connection; readers never block the writer.
        self.conn = sqlite3.connect(self.path, timeout=60)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def cached_fundamentals(self, symbol, exchange, source, max_age_days) -> CompanyFundamentals | None:
        row = self.conn.execute("SELECT fetched_at, payload FROM fundamentals_cache WHERE symbol=? AND exchange=? AND source=?",
                                (symbol, exchange, source)).fetchone()
        if not row:
            return None
        fetched = datetime.fromisoformat(row["fetched_at"])
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        if max_age_days is not None and datetime.now(timezone.utc) - fetched > timedelta(days=max_age_days):
            return None
        return CompanyFundamentals.from_dict(json.loads(row["payload"]))

    def save_fundamentals(self, f: CompanyFundamentals, provider: str | None = None) -> str | None:
        """Returns the previously cached latest period if a NEW filing period has appeared.
        Keyed by provider name (what cached_fundamentals looks up), not the data's own source label."""
        key = provider or f.source
        prev = self.conn.execute("SELECT latest_period FROM fundamentals_cache WHERE symbol=? AND exchange=? AND source=?",
                                 (f.symbol, f.exchange, key)).fetchone()
        latest = f.annuals[0].period_end.isoformat() if f.annuals else None
        self.conn.execute("INSERT OR REPLACE INTO fundamentals_cache VALUES (?,?,?,?,?,?)",
                          (f.symbol, f.exchange, key, f.fetched_at.isoformat(), latest, json.dumps(f.to_dict())))
        self.conn.commit()
        if prev and prev["latest_period"] and latest and prev["latest_period"] != latest:
            return prev["latest_period"]
        return None

    def last_run(self, symbol, exchange) -> dict | None:
        row = self.conn.execute("SELECT * FROM runs WHERE symbol=? AND exchange=? ORDER BY run_at DESC, id DESC LIMIT 1",
                                (symbol, exchange)).fetchone()
        return {k: row[k] for k in row.keys() if k != "payload"} if row else None

    def save_run(self, result: dict, report_path: str | None) -> int:
        d, c = result["decision"], result["company"]
        lv = d.get("levels") or {}
        cur = self.conn.execute(
            "INSERT INTO runs (run_at, symbol, exchange, price, price_source, signal, status, confidence, fair_value,"
            " buy_below, sell_above, margin_of_safety, quality_score, model_version, latest_period, report_path, payload)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (result["run_at"], c["symbol"], c["exchange"], result["price"]["price"], result["price"]["source"],
             d["signal"], d["status"], d["confidence"], lv.get("fair_value"), lv.get("buy_below"), lv.get("sell_above"),
             lv.get("margin_of_safety"), result["quality"].get("score"), result["model_version"], c["latest_period"],
             report_path, json.dumps(result, default=str)))
        self.conn.commit()
        return cur.lastrowid

    def history(self, symbol, exchange, limit=30) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM runs WHERE symbol=? AND exchange=? ORDER BY run_at DESC, id DESC LIMIT ?",
                                 (symbol, exchange, limit)).fetchall()
        return [{k: r[k] for k in r.keys() if k != "payload"} for r in rows]
