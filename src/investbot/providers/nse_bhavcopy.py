"""Prices from NSE's official daily bhavcopy (sec_bhavdata_full_DDMMYYYY.csv): one file, closing price of every
listed security. Looked for first in the usual drop folders (if you download it yourself), then fetched from
NSE's public archive (same host and user-agent setting as the XBRL files). One download per trading day,
cached in data/bhavcopy/."""
from __future__ import annotations

import csv
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ..config import PROJECT_ROOT
from ..models import PriceQuote
from .base import ProviderError

CACHE = PROJECT_ROOT / "data" / "bhavcopy"
URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"
SERIES_PRIORITY = ["EQ", "BE", "BZ", "SM", "ST"]   # main board first, then trade-to-trade and SME boards
IST = timezone(timedelta(hours=5, minutes=30))
_lock = threading.Lock()
_table: dict = {}


def _file_date(p: Path) -> date | None:
    try:
        return datetime.strptime(p.stem.rsplit("_", 1)[-1], "%d%m%Y").date()
    except ValueError:
        return None


def _local_files() -> list[Path]:
    dirs = [CACHE, PROJECT_ROOT, PROJECT_ROOT / "data" / "inbox", Path.home() / "Downloads"]
    return [p for d in dirs if d.exists() for p in d.glob("sec_bhavdata_full_*.csv") if _file_date(p)]


def latest_file(today: date | None = None, lookback: int = 7, download: bool = True) -> Path:
    today = today or datetime.now(IST).date()
    have = {_file_date(p): p for p in _local_files()}
    if download:
        from ..nse.fetch import FetchError, fetch
        for i in range(lookback):
            d = today - timedelta(days=i)
            if d in have:
                break
            if d.weekday() >= 5:
                continue
            try:
                have[d] = fetch(URL.format(d=d), CACHE, delay=0.3, retries=0, expect="csv")
                break
            except FetchError:
                continue  # holiday / not yet published: try the previous trading day
    if not have:
        raise ProviderError("No NSE bhavcopy found or downloadable (nseindia.com > Market data > "
                            "Bhavcopy: put sec_bhavdata_full_DDMMYYYY.csv in the project folder)")
    return have[max(have)]


def load(path: Path) -> dict:
    out = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = csv.reader(fh)
        hdr = [h.strip() for h in next(rows)]
        ix = {h: i for i, h in enumerate(hdr)}
        for r in rows:
            r = [c.strip() for c in r]
            if len(r) < len(hdr):
                continue
            sym, series = r[ix["SYMBOL"]].upper(), r[ix["SERIES"]]
            if series not in SERIES_PRIORITY:
                continue
            try:
                close = float(r[ix["CLOSE_PRICE"]])
                day = datetime.strptime(r[ix["DATE1"]], "%d-%b-%Y").date()
            except ValueError:
                continue
            prev = out.get(sym)
            if prev is None or SERIES_PRIORITY.index(series) < SERIES_PRIORITY.index(prev[2]):
                out[sym] = (close, day, series)
    return out


class NSEBhavcopyProvider:
    name = "nse"

    def get_price(self, symbol: str, exchange: str = "NSE") -> PriceQuote:
        with _lock:
            if not _table:
                path = latest_file()
                _table.update(load(path))
                _table["__file__"] = path.name
        hit = _table.get(symbol.upper())
        if hit is None:
            raise ProviderError(f"{symbol} not in NSE bhavcopy {_table.get('__file__')} (suspended, delisted or "
                                "not an equity series)")
        close, day, series = hit
        return PriceQuote(price=close, as_of=datetime(day.year, day.month, day.day, 15, 30, tzinfo=IST),
                          source=f"NSE bhavcopy {day:%d-%b-%Y} ({series})", currency="INR")


# ---------------------------------------------------------------------------------------------------------------
# Recent trading activity (tradability, liquidity) from the last ~30 calendar days of bhavcopies.
MISSING = CACHE / "missing-days.txt"     # weekdays with no bhavcopy (exchange holidays), so they are not re-requested


def _missing() -> set:
    return set(MISSING.read_text().split()) if MISSING.exists() else set()


def recent_files(days_back: int = 30, today: date | None = None, download: bool = True) -> list[Path]:
    """Bhavcopies for every trading day in the last `days_back` calendar days (newest first)."""
    from ..nse.fetch import FetchError, fetch
    today = today or datetime.now(IST).date()
    have = {_file_date(p): p for p in _local_files()}
    miss = _missing()
    out = []
    for i in range(days_back + 1):
        d = today - timedelta(days=i)
        if d in have:
            out.append(have[d])
            continue
        if d.weekday() >= 5 or not download or d.isoformat() in miss:
            continue
        try:
            out.append(fetch(URL.format(d=d), CACHE, delay=0.3, retries=0, expect="csv"))
        except FetchError:
            if i >= 2:   # today / yesterday may simply not be published yet
                CACHE.mkdir(parents=True, exist_ok=True)
                with open(MISSING, "a") as fh:
                    fh.write(d.isoformat() + "\n")
    return out


def load_activity(path: Path) -> dict:
    """symbol -> (close, day, series, traded value in rupees) for equity series."""
    out = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = csv.reader(fh)
        hdr = [h.strip() for h in next(rows)]
        ix = {h: i for i, h in enumerate(hdr)}
        for r in rows:
            r = [c.strip() for c in r]
            if len(r) < len(hdr) or r[ix["SERIES"]] not in SERIES_PRIORITY:
                continue
            try:
                close = float(r[ix["CLOSE_PRICE"]])
                day = datetime.strptime(r[ix["DATE1"]], "%d-%b-%Y").date()
                value = float(r[ix["TURNOVER_LACS"]]) * 1e5
            except ValueError:
                continue
            sym, series = r[ix["SYMBOL"]].upper(), r[ix["SERIES"]]
            prev = out.get(sym)
            if prev is None or SERIES_PRIORITY.index(series) < SERIES_PRIORITY.index(prev[2]):
                out[sym] = (close, day, series, value)
    return out


def activity(days_back: int = 30, download: bool = True) -> dict:
    """symbol -> {close, last_date, series, days_traded, trading_days, adtv} over the last `days_back` days.
    adtv = average daily traded value in rupees over the trading days in the window (0 on days not traded)."""
    files = recent_files(days_back, download=download)
    per_day = [load_activity(p) for p in files]
    n = len(per_day)
    out = {}
    for day in per_day:            # newest first
        for sym, (close, d, series, value) in day.items():
            x = out.setdefault(sym, {"close": close, "last_date": d, "series": series, "days_traded": 0, "value": 0.0})
            x["days_traded"] += 1
            x["value"] += value
    for x in out.values():
        x["trading_days"] = n
        x["adtv"] = x["value"] / n if n else 0.0
    out["__window__"] = {"files": n, "newest": max((_file_date(p) for p in files), default=None)}
    return out
