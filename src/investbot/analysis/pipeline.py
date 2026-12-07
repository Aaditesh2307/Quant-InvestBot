"""One pass over every company: load its filings (aliases merged, unit errors repaired), build the trend, screen it
(tradable, size, valuation, Piotroski, freshness). Shared by `investbot trends`, the dashboard and the PDF."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from ..nse import series, universe
from .screen import Screen, freshness, screen
from .trends import Trend, build


@dataclass
class Result:
    trend: Trend
    screen: Screen


def run(conn: sqlite3.Connection, symbols: list[str] | None = None, download: bool = True, cfg: dict | None = None,
        today: date | None = None) -> tuple[list[Result], list[str], dict]:
    from ..providers import nse_bhavcopy
    if download:
        universe.refresh_reference()
    try:
        act = nse_bhavcopy.activity(30, download=download)
    except Exception:  # offline: every company will show "not traded" -> say so in freshness
        act = {"__window__": {"files": 0, "newest": None}}
    syms = [s.upper() for s in symbols] if symbols else universe.symbols(conn)
    out, failed, seen = [], [], set()
    for s in syms:
        try:
            sr = series.load(conn, s)
            if sr.symbol in seen:        # an old symbol of a company already done
                continue
            seen.add(sr.symbol)
            t = build(sr)
            t.screen = screen(t, sr, act, cfg, today)
            out.append(Result(t, t.screen))
        except Exception as e:  # one malformed filing must not stop a 2,000-company run
            failed.append(f"{s}: {type(e).__name__}: {e}")
    from .screen import sector_relative
    sector_relative([r.screen for r in out])
    fresh = freshness([r.trend for r in out], today)
    fresh["prices"] = (act.get("__window__") or {})
    return out, failed, fresh


def load_cfg() -> dict:
    """Screen settings; also applies backtest-validated trend weights (reports/backtest/recommended_weights.json is
    written only when weights chosen on early dates also beat the current ones on later, unseen dates)."""
    import json
    from ..config import PROJECT_ROOT, load_settings
    from . import trends
    f = PROJECT_ROOT / "reports" / "backtest" / "recommended_weights.json"
    if f.exists():
        try:
            trends.W.update(json.loads(f.read_text())["weights"])
        except (ValueError, KeyError):
            pass
    return dict(load_settings().get("screen", {}))
