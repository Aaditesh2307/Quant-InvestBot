"""investbot analyze TCS INFY | investbot watchlist | investbot history TCS"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from .analysis import analyze
from .analysis.engine import failed_result
from .config import PROJECT_ROOT, load_dotenv, load_settings
from .providers import ProviderError, get_fundamentals_provider, get_price_provider
from .providers.base import TransientError
from .reports import render_summary
from .reports.render import SUMMARY_HEADERS, pct, rating_label, rs, sort_results, summary_row
from .storage import Store


def keep_awake() -> None:
    """macOS: stop idle sleep for as long as this process runs (a sleeping Mac silently pauses long imports).
    Closing the lid on battery still sleeps; that is the user's call."""
    if sys.platform == "darwin":
        import os
        import shutil
        import subprocess
        if shutil.which("caffeinate"):
            try:
                subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass


def run_symbols(symbols: list[str], args) -> int:
    """Rate symbols. Network fetches (Yahoo statements + prices) run in parallel worker threads, each with its own
    DB connection and providers; reports and run records are written by this thread only, in completion order.
    Ratings are pure functions of the fetched data, so parallelism cannot change any result."""
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed

    settings = load_settings(args.settings, {
        "valuation": {"discount_rate": args.discount_rate, "terminal_growth": args.terminal_growth},
        "signal": {"margin_of_safety": args.mos}})
    store = Store(args.db)
    now = datetime.now(timezone.utc)
    out_dir = Path(args.out) / now.astimezone().strftime("%Y-%m-%d")  # local date
    results, failures = [], 0
    local = threading.local()

    def providers():
        if not hasattr(local, "store"):
            local.store = Store(store.path)
            if args.fundamentals == "nse":
                from .providers.nse_provider import NSEXBRLProvider
                local.fprov = NSEXBRLProvider(store.path)
            elif args.fundamentals == "auto":
                from .providers.auto_provider import AutoProvider
                local.fprov = AutoProvider(local.store, settings)
            else:
                local.fprov = get_fundamentals_provider(args.fundamentals)
            local.pprov = get_price_provider(args.price_source)
        return local.store, local.fprov, local.pprov

    v3 = args.fundamentals == "nse" and str(settings.get("model_version", "")).startswith("3")

    def work_v3(sym: str, st, pprov) -> dict:
        """Model v3 (NSE filings only): data checks, business type, growth range, value driver, rulebook."""
        from .nse.series import NoFilings
        from .v3 import engine as v3engine
        try:
            q = pprov.get_price(sym, args.exchange)
            px, px_date = q.price, q.as_of.date().isoformat()
        except TransientError as e:
            return {"transient": True, "symbol": sym, "reason": str(e)}
        except Exception:
            px, px_date = None, None          # the engine falls back to the bhavcopy close
        try:
            return v3engine.analyze(st.conn, sym, px, px_date, settings, now=now)
        except NoFilings as e:
            return failed_result(sym, args.exchange, "fundamentals", str(e), settings, now)
        except Exception as e:  # one company's numbers must not abort the run
            return failed_result(sym, args.exchange, "analysis", f"{type(e).__name__}: {e}", settings, now)

    def work(raw: str) -> dict:
        sym = raw.strip().upper()
        st, fprov, pprov = providers()
        if v3:
            return work_v3(sym, st, pprov)
        try:
            f = _load_fundamentals(sym, args, st, fprov, settings)
        except TransientError as e:
            return {"transient": True, "symbol": sym, "reason": str(e)}
        except ProviderError as e:
            return failed_result(sym, args.exchange, "fundamentals", str(e), settings, now)
        except Exception as e:
            return failed_result(sym, args.exchange, "fundamentals", f"{type(e).__name__}: {e}", settings, now)
        try:
            price = pprov.get_price(sym, args.exchange)
        except TransientError as e:
            return {"transient": True, "symbol": sym, "reason": str(e)}
        except Exception as e:
            return failed_result(sym, args.exchange, "price", str(e), settings, now)
        try:
            return analyze(f, price, settings, now, trend=_trend_for(sym, st))
        except Exception as e:  # a bug in one company's numbers must not abort the whole run
            return failed_result(sym, args.exchange, "analysis", f"{type(e).__name__}: {e}", settings, now)

    if getattr(args, "skip_fresh", False):
        mv = settings.get("model_version")
        # "Fresh" = rated today AND after the latest filing import (new data must always be re-rated).
        since = now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        try:
            last_import = store.conn.execute("SELECT MAX(fetched_at) FROM nse_filings").fetchone()[0]
        except Exception:
            last_import = None
        since = max(since, last_import or "")
        # a changed threshold or setting also makes every earlier rating stale
        for cf in ("rating_rules.toml", "settings.toml"):
            cp = PROJECT_ROOT / "config" / cf
            if cp.exists():
                since = max(since, datetime.fromtimestamp(cp.stat().st_mtime, timezone.utc).isoformat())
        fresh = {r[0] for r in store.conn.execute(
            "SELECT symbol FROM runs WHERE run_at >= ? AND model_version = ? AND payload NOT LIKE '%\"failed\": true%' "
            "AND coalesce(json_extract(payload,'$.company.source'),'') LIKE ?",
            # run_at is stored in UTC: compare against local midnight converted to UTC (IST runs after
            # midnight would otherwise count as "yesterday").
            (since, mv,
             {"nse": "nse%", "yfinance": "yfinance"}.get(args.fundamentals, "%")))}   # same data source only
        before = len(symbols)
        symbols = [s for s in symbols if s.strip().upper() not in fresh]
        print(f"Resuming: {before - len(symbols)} already rated since the last import (model {mv}); {len(symbols)} to go")
    pp = get_price_provider(args.price_source)
    if hasattr(pp, "prefetch") and len(symbols) > 5:
        print(f"Fetching {len(symbols)} prices in bulk…", flush=True)
        print(f"  {pp.prefetch(symbols, args.exchange)} prices received", flush=True)
    workers = max(1, int(getattr(args, "workers", 3) or 1))
    total = len(symbols)
    deferred = []
    from .reports.live import Progress
    prog = Progress(f"Rating {total:,} compan{'y' if total == 1 else 'ies'}", total, store.path) if total > 1 else None
    if total > 50:
        keep_awake()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, s) for s in symbols]
        for n, fut in enumerate(as_completed(futures), 1):
            result = fut.result()
            if prog:
                prog.update(n, ok=len(results), errors=failures,
                            note=f"last: {result.get('symbol') or result.get('company', {}).get('symbol', '')}")
            if result.get("transient"):   # keep the previous rating; do not record a NO SIGNAL over it
                deferred.append(result["symbol"])
                continue
            sym = result["company"]["symbol"]
            failures += bool(result.get("failed"))
            store.save_run(result, None)     # the company page is built on request (dashboard --serve)
            if result.get("v3"):
                from .v3.checks import log_result
                log_result(store.conn, result)
            results.append(result)
            if total <= 60 or n % 25 == 0 or n == total:
                print(f"  [{n}/{total}] {sym:<12} {rating_label(result)}", flush=True)
            if args.verbose:
                for reason in result["decision"]["reasons"]:
                    print(f"{'':<8}- {reason}")
    if prog:
        prog.finish(f"{total - failures - len(deferred):,} rated, {failures} without data")
    if deferred:
        print(f"\n{len(deferred)} compan(ies) skipped because Yahoo rate-limited us; their previous ratings are kept. "
              "Run the same command again later: it resumes with only these (and anything not rated today).")
    print_table(results)
    if results:
        summary = render_summary(results, out_dir)
        print(f"\nSummary: {summary}")
        if len(results) <= 10:
            from urllib.parse import quote as _q
            print("Company pages (with `investbot dashboard --serve` running):")
            for r in results:
                print(f"  http://127.0.0.1:8765/company.html?s={_q(r['company']['symbol'])}")
    if failures:
        print(f"{failures} symbol(s) could not be analyzed; they are recorded as NO SIGNAL with the reason.")
    refresh_dashboard(args.db)
    return 1 if failures == len(symbols) else 0


def _trend_for(sym: str, store) -> dict | None:
    """The company's recent business direction from imported NSE filings (any period), or None."""
    try:
        from .analysis.trends import build
        from .nse import series
        t = build(series.load(store.conn, sym))
    except Exception:
        return None
    if t.latest is None:
        return None
    return {"verdict": t.verdict, "score": t.score, "as_of": t.latest.label, "against": t.compare.get("against"),
            "sequential": not str(t.compare.get("against", "")).startswith("the same quarter")}


def _load_fundamentals(sym, args, store, fprov, settings):
    """Fresh cache -> provider -> stale cache (with a note). Raises ProviderError only if all fail."""
    # NSE filings are already parsed into the local DB: re-deriving is instant and always reflects the latest
    # ingested filings and parser fixes, so the cache would only serve stale statements.
    if not args.refresh and fprov.name not in ("nse", "auto"):  # auto caches its Yahoo part itself
        f = store.cached_fundamentals(sym, args.exchange, fprov.name, settings["data"]["fundamentals_cache_days"])
        if f is not None:
            return f
    try:
        f = fprov.get_fundamentals(sym, args.exchange)
    except ProviderError as e:
        f = store.cached_fundamentals(sym, args.exchange, fprov.name, max_age_days=None)
        if f is None:
            raise
        f.notes.append(f"Refetch failed ({e}); using cached statements fetched {f.fetched_at:%Y-%m-%d}")
        return f
    old = store.save_fundamentals(f, fprov.name) if fprov.name != "auto" else None
    if old:
        f.notes.append(f"New annual statements since last run (was FY {old}, now FY {f.annuals[0].period_end})")
    return f


def print_table(results: list[dict]) -> None:
    """Console version of the summary: same columns, sorted by rating then margin of safety."""
    if not results:
        return
    rows = [summary_row(r, why_width=70) for r in sort_results(results)]
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(SUMMARY_HEADERS)]
    right = {3, 4, 5, 6, 7}
    fmt = lambda row: "  ".join(c.rjust(w) if i in right else c.ljust(w) for i, (c, w) in enumerate(zip(row, widths)))
    print()
    print(fmt(SUMMARY_HEADERS))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt(r))
    counts = {}
    for r in results:
        counts[rating_label(r)] = counts.get(rating_label(r), 0) + 1
    print("\n" + " · ".join(f"{k}: {v}" for k, v in counts.items()))


def cmd_history(args) -> int:
    rows = Store(args.db).history(args.symbol.upper(), args.exchange, args.limit)
    if not rows:
        print("No runs yet.")
        return 0
    print(f"{'RUN':<20}{'SIGNAL':<11}{'PRICE':>12}{'FAIR':>12}{'MoS':>8}  FY")
    for r in rows:
        print(f"{r['run_at'][:19]:<20}{r['signal']:<11}{rs(r['price']):>12}{rs(r['fair_value']):>12}"
              f"{pct(r['margin_of_safety']):>8}  {r['latest_period']}")
    return 0


def ingest(csv_paths, store, delay=1.0, cache=None, limit=None, skip_imported=False, workers=2) -> dict:
    """Incremental by design: a filing already in the database is never downloaded or parsed again; only new
    (or previously failed) filings are fetched. With skip_imported, CSV files seen before (same content) are
    skipped entirely. Returns what changed so callers can re-rate only the affected companies."""
    import sqlite3

    from .nse import store as nse_store
    from .nse.fetch import FetchError, fetch
    from .nse.filings import parse_listing_csv
    from .nse.xbrl import parse_xbrl

    conn = store.conn
    nse_store.init(conn)
    now = datetime.now(timezone.utc).isoformat()
    used, skipped, new_total = [], [], 0
    for path in csv_paths:
        if skip_imported and nse_store.csv_already_imported(conn, path):
            skipped.append(str(path))
            continue
        rows = parse_listing_csv(path)
        new, missing = nse_store.register(conn, rows)
        new_total += new
        used.append((str(path), len(rows), new))
        print(f"{Path(path).name}: {len(rows)} rows, {new} new filings, {len(rows) - new - missing} already in the "
              f"database (skipped), {missing} listed without an XBRL file")
    print("Checking which new filings are needed (duplicates and superseded revisions are skipped)...", flush=True)
    from .reports.live import Progress as _P
    _P("Preparing import: checking which filings are needed", 0, store.path)
    skipped_n = nse_store.mark_redundant(conn)
    if skipped_n:
        print(f"{skipped_n} filing(s) not needed (standalone duplicates of consolidated filings, superseded revisions): "
              "not downloaded")
    # Priority: annual results (valuation) -> half-year (balance sheet, cash flow) -> other quarters (trends);
    # newest period first within each. An interrupted import therefore always has the most useful data.
    pending = conn.execute("""SELECT xbrl_url FROM nse_filings WHERE status IN ('pending','error') ORDER BY
        CASE relating_to WHEN 'Fourth Quarter' THEN 0 WHEN 'Annual' THEN 0 WHEN 'Second Quarter' THEN 1 ELSE 2 END,
        period_ended DESC, disseminated DESC""").fetchall()
    if limit:
        pending = pending[:limit]
    cache = Path(cache or PROJECT_ROOT / "data" / "xbrl")
    ok = err = 0
    symbols = set()
    if pending:
        print(f"Downloading/parsing {len(pending)} new filing(s) with {workers} parallel download(s) "
              f"(~{len(pending) * delay / workers / 60:.0f} min)", flush=True)

    def get(url):  # network + parse in worker threads; database writes stay on this thread
        local = fetch(url, cache, delay=delay)
        return local, parse_xbrl(local.read_bytes())

    from concurrent.futures import ThreadPoolExecutor
    from .reports.live import Progress
    prog = Progress("Importing NSE filings", len(pending), store.path) if pending else None
    if len(pending) > 50:
        keep_awake()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        urls = [r["xbrl_url"] for r in pending]
        for n, (url, fut) in enumerate(zip(urls, [pool.submit(get, u) for u in urls]), 1):
            try:
                local, parsed = fut.result()
                nse_store.save_parsed(conn, url, parsed, local, datetime.now(timezone.utc).isoformat())
                ok += 1
                if parsed.symbol:
                    symbols.add(parsed.symbol.upper())
            except (FetchError, sqlite3.Error, Exception) as e:  # one bad file must not stop the batch
                nse_store.mark_error(conn, url, f"{type(e).__name__}: {e}")
                err += 1
            prog.update(n, ok, err)
            if n % 100 == 0 or n == len(pending):
                print(f"  {n}/{len(pending)}  ok={ok} errors={err}", flush=True)
    if prog:
        prog.finish(f"{ok:,} imported, {err} errors")
    for path, nrows, new in used:  # mark only after the download pass, so an interrupted run is redone
        nse_store.mark_csv_imported(conn, path, nrows, new, now)
    tot = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM nse_filings GROUP BY status")}
    return {"csvs": used, "skipped_csvs": skipped, "new_filings": new_total, "parsed": ok, "errors": err,
            "symbols": sorted(symbols), "status": tot}


def cmd_nse_ingest(args) -> int:
    res = ingest(args.csv, Store(args.db), args.delay, args.cache, args.limit, workers=getattr(args, "workers", 2))
    print("Filings by status:", res["status"])
    refresh_dashboard(args.db)
    return 0 if res["errors"] == 0 else 1


def cmd_calibrate(args) -> int:
    """Rate a broad large-cap index and check the model is not lopsided (e.g. most of the Nifty 50 SELL)."""
    import json
    syms = read_watchlist(args.file)
    settings = load_settings()
    run_symbols(syms, argparse.Namespace(exchange="NSE", db=args.db, fundamentals="nse", price_source="nse",
                                         settings=None, mos=None, discount_rate=None, terminal_growth=None,
                                         refresh=False, out=args.out, verbose=False))
    store = Store(args.db)
    rows = [dict(r) for r in store.conn.execute(
        f"SELECT symbol, signal, status FROM runs r WHERE id = (SELECT MAX(id) FROM runs WHERE symbol=r.symbol) "
        f"AND symbol IN ({','.join('?' * len(syms))})", syms)]
    rated = [r for r in rows if r["signal"] in ("BUY", "WATCH", "HOLD", "EXPENSIVE", "SELL", "AVOID")]
    counts = {}
    for r in rows:
        counts[r["signal"]] = counts.get(r["signal"], 0) + 1
    n = len(rated) or 1
    sell, buy = (counts.get("SELL", 0) + counts.get("EXPENSIVE", 0)) / n, counts.get("BUY", 0) / n
    sig = settings["signal"]
    problems = []
    if sell > sig["calibration_max_sell_share"]:
        problems.append(f"{sell:.0%} of rated large caps are SELL / EXPENSIVE (limit {sig['calibration_max_sell_share']:.0%}): "
                        "assumptions are probably too harsh")
    if buy > sig["calibration_max_buy_share"]:
        problems.append(f"{buy:.0%} are BUY (limit {sig['calibration_max_buy_share']:.0%}): assumptions probably too generous")
    if len(rated) < len(syms) / 2:
        problems.append(f"only {len(rated)}/{len(syms)} could be rated: calibration inconclusive")
    out = {"run_at": datetime.now().isoformat(timespec="minutes"), "model_version": settings.get("model_version"),
           "index": Path(args.file).stem, "counts": counts, "rated": len(rated), "total": len(syms),
           "ok": not problems, "problems": problems}
    path = PROJECT_ROOT / "reports" / "calibration.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2))
    print(f"\nCalibration on {out['index']}: {counts}")
    print("OK: rating distribution is plausible." if not problems else "WARNING:\n  " + "\n  ".join(problems))
    refresh_dashboard(args.db)
    return 0 if not problems else 1


def find_new_csvs(store) -> tuple[list[Path], list[Path]]:
    """Results CSVs in the project folder, data/inbox/ or ~/Downloads, split into (new, already imported)."""
    from .nse import store as nse_store
    nse_store.init(store.conn)
    dirs = [PROJECT_ROOT, PROJECT_ROOT / "data" / "inbox", Path.home() / "Downloads"]
    found = []
    for d in dirs:
        if d.exists():
            found += sorted(p for p in d.glob("*.csv") if p.name.upper().startswith("CF-FR") or d != Path.home() / "Downloads")
    found = list(dict.fromkeys(found))
    new = [p for p in found if not nse_store.csv_already_imported(store.conn, p)]
    return new, [p for p in found if p not in new]


def cmd_daily(args) -> int:
    """Daily update: import only NEW results CSVs, download only NEW filings, re-rate only the companies they
    touch, refresh prices for companies that already have a valuation, rebuild the dashboard, report changes."""
    store = Store(args.db)
    csvs = [Path(p) for p in args.csv] if args.csv else find_new_csvs(store)[0]
    print(f"Daily update · {datetime.now():%Y-%m-%d %H:%M}")
    res = {"symbols": [], "new_filings": 0, "parsed": 0, "errors": 0}
    if csvs:
        res = ingest(csvs, store, args.delay, skip_imported=True)
        if res["skipped_csvs"]:
            print(f"Skipped {len(res['skipped_csvs'])} CSV(s) already imported.")
    else:
        print("No new results CSV found (project folder, data/inbox/, ~/Downloads). Refreshing prices only.")
    from .analysis import daily as daily_mod
    if not args.no_prices:
        newest, added = daily_mod.sync_daily_prices(store.conn, quiet=True)
        print(f"Prices: NSE bhavcopy up to {newest} ({added} new trading day(s) stored, keyed by ISIN)")
    affected = set(res["symbols"])
    valued = {r[0] for r in store.conn.execute(
        "SELECT symbol FROM runs r WHERE id = (SELECT MAX(id) FROM runs WHERE symbol=r.symbol AND exchange='NSE') "
        "AND fair_value IS NOT NULL")}
    before = {r[0]: (r[1], r[2]) for r in store.conn.execute(
        "SELECT symbol, signal, status FROM runs r WHERE id = (SELECT MAX(id) FROM runs WHERE symbol=r.symbol)")}
    targets = sorted(affected | (valued if not args.no_prices else set()))
    print(f"{res['new_filings']} new filing(s), {res['parsed']} parsed, {res['errors']} failed · "
          f"{len(affected)} compan(ies) with new filings · {len(valued)} with a valuation get a price refresh")
    if targets:
        run_symbols(targets, argparse.Namespace(exchange="NSE", db=args.db, fundamentals="nse", price_source="nse",
                                                 settings=None, mos=None, discount_rate=None, terminal_growth=None,
                                                 refresh=False, out=args.out, verbose=False))
    changes = []
    for sym, sig, st in store.conn.execute(
            "SELECT symbol, signal, status FROM runs r WHERE id = (SELECT MAX(id) FROM runs WHERE symbol=r.symbol)"):
        if sym in targets and before.get(sym) and before[sym] != (sig, st):
            changes.append(f"  {sym:<12} {before[sym][0]} / {before[sym][1]}  →  {sig} / {st}")
    print("\nRating changes today:" if changes else "\nNo rating changes today.")
    for c in changes:
        print(c)
    alerts = daily_mod.snapshot_and_alerts(store.conn)
    print(f"\nAlerts ({len(alerts)}):" if alerts else "\nNo price alerts today.")
    for _, sym, kind, price, level, note in alerts:
        print(f"  {sym:<12} {kind:<18} {note}")
    print("Today's ratings saved as a dated snapshot (paper-trading record): `investbot paper` reviews them.")
    refresh_dashboard(args.db)
    return 0


def cmd_nse_coverage(args) -> int:
    from .providers.nse_provider import NSEXBRLProvider
    store = Store(args.db)
    try:
        f = NSEXBRLProvider(store.path).get_fundamentals(args.symbol)
    except ProviderError as e:
        print(e)
        return 1
    print(f"{f.name} ({f.symbol}) · {f.basis} · type {f.company_type}")
    for n in f.notes:
        print(f"  note: {n}")
    if not f.annuals:
        print("  No ~12-month periods found. Ingest annual results or 4th-quarter filings (their YTD column is the full year).")
        return 0
    fields = ["revenue", "net_income", "depreciation", "interest_expense", "shares_outstanding", "unusual_items",
              "total_assets", "total_liabilities", "common_equity", "total_debt", "current_assets",
              "operating_cash_flow", "capex", "dividends_paid"]
    print(f"  {'FY end':<12}" + "".join(f"{x[:10]:>11}" for x in fields))
    for a in f.annuals:
        print(f"  {a.period_end!s:<12}" + "".join(f"{('✓' if getattr(a, x) is not None else '·'):>11}" for x in fields))
    from .nse.mapping import MAPS
    dmap, imap = MAPS.get(next(iter(f.notes)).split("format ")[1].split(";")[0] if f.notes else "INDAS", MAPS["INDAS"])
    unverified = sorted(k for k, (_, ok) in {**dmap, **imap}.items() if not ok)
    print("  ✓ = found, · = missing." + (f" Unverified mappings for this format: {', '.join(unverified)}" if unverified else ""))
    return 0


def _print_rows(headers: list[str], rows: list[list[str]], right: set[int] = frozenset()) -> None:
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    fmt = lambda row: "  ".join(c.rjust(w) if i in right else c.ljust(w) for i, (c, w) in enumerate(zip(row, widths)))
    print(fmt(headers))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print(fmt(r))


def cmd_trends(args) -> int:
    """How companies are moving, from every ingested filing (quarterly + half-year + annual)."""
    import sqlite3
    from .analysis.trends import build
    from .nse import series
    from .reports.render import render_markdown
    from .reports.trend_render import SUMMARY_HEADERS as TH, detail_blocks, sort, summary_row, write_summary
    store = Store(args.db)
    from .nse import store as nse_store
    conn = sqlite3.connect(store.path)
    nse_store.init(conn)
    from .analysis import pipeline
    from .nse import universe
    syms = [s.upper() for s in args.symbols] or universe.symbols(conn)
    if not syms:
        print("No ingested NSE filings. Import a results CSV first (menu option 1).")
        return 1
    periods = conn.execute("SELECT period_ended, relating_to, COUNT(DISTINCT symbol) FROM nse_filings WHERE status='ok' "
                           "GROUP BY 1, 2 ORDER BY 1 DESC, 3 DESC").fetchall()
    out_dir = Path(args.out) / datetime.now().strftime("%Y-%m-%d")
    results, failed, fresh = pipeline.run(conn, syms if args.symbols else None, cfg=pipeline.load_cfg())
    trends = [r.trend for r in results]
    if not args.symbols:
        from .analysis import backtest
        n = backtest.paper_snapshot(conn, results)
        print(f"Paper portfolio: {n} investable IMPROVING / DETERIORATING calls recorded at today's prices "
              "(`investbot paper` shows how they have done since).")
    import json as _json
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "trends_meta.json").write_text(_json.dumps({k: str(v) if hasattr(v, "isoformat") else v for k, v in
                                                           {**fresh, "prices": str(fresh.get("prices"))}.items()}, indent=1))
    if fresh["stale"]:
        print(f"!! STALE DATA: the latest results loaded are for the quarter ended {fresh['latest']}, but results up to "
              f"{fresh['due']} are already due ({fresh['quarters_behind']} quarter(s) behind). Import the newer results "
              "before acting on any of this.\n")
    if len(syms) == 1 and trends:
        t = trends[0]
        print(render_markdown(detail_blocks(t)))
        print(f"Report: http://127.0.0.1:8765/company.html?s={t.symbol} (investbot dashboard --serve)")
        return 0
    note = ("Data loaded: " + "; ".join(f"{pe} {rt or ''}: {n} companies" for pe, rt, n in periods[:8])
            + (" …" if len(periods) > 8 else ""))
    path = write_summary(trends, out_dir, note)
    ts = sort(trends)
    counts = {}
    for t in ts:
        counts[t.verdict] = counts.get(t.verdict, 0) + 1
    print(note)
    print(" · ".join(f"{k}: {v}" for k, v in counts.items()))
    show = ts if args.all or len(ts) <= 2 * args.top else ts[:args.top] + ts[-args.top:]
    cols = [TH.index(h) for h in ("Symbol", "Status", "Trend", "Score", "Revenue", "Rev Δ", "Core profit Δ", "Margin",
                                    "Margin Δ", "OCF/Profit", "F-score", "Mkt cap (cr)", "P/E (TTM)", "Flags")]
    print()
    _print_rows([TH[i] for i in cols], [[summary_row(t, 40)[i] for i in cols] for t in show], right={3, 4, 5, 6, 7, 8, 9, 10, 11, 12})
    if show is not ts:
        print(f"\n(top {args.top} and bottom {args.top} shown; all {len(ts)} in the report / spreadsheet)")
    for f in failed[:10]:
        print(f"  failed: {f}")
    print(f"\nReport: {path}\nSpreadsheet: {path.parent / 'trends.csv'}")
    refresh_dashboard(args.db)
    return 0


def cmd_backtest(args) -> int:
    import sqlite3
    from .analysis import backtest, pipeline
    from .nse import store as nse_store
    conn = sqlite3.connect(Store(args.db).path)
    nse_store.init(conn)
    print("Point-in-time backtest of the trend score (prices downloaded once, then cached in the database)...")
    rows = backtest.run(conn, pipeline.load_cfg())
    summ = backtest.summarise(rows)
    path = backtest.write_report(rows, summ, Path(args.out))
    p = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    for h, res in summ["by"].items():
        print(f"\n{h} forward excess return after costs, by trend-score quintile (Q1 = lowest score):")
        print("  " + "  ".join(f"Q{i + 1} {p(m)}" for i, (m, _) in enumerate(res["quintiles"])) +
              f"   (Q5 beat Q1 on {res['q5_beats_q1']} dates; Piotroski Q5-Q1 {p(res['piotroski_q5_minus_q1'])})")
        print("  " + " · ".join(f"{v} {p(m)} (n={n})" for v, (m, n) in res["verdict"].items()))
    wt = summ["weights"]
    print(f"\nWeights: best on training dates = {wt['chosen_on_train']}; test-date 6M Q5-Q1 {p(wt['test_spread'])} vs current "
          f"{p(wt['current_test_spread'])} -> {'ADOPTED' if wt['adopt'] else 'current weights kept'}")
    print(f"\nReport: {path}")
    return 0


def cmd_paper(args) -> int:
    import sqlite3
    from .analysis import backtest
    conn = sqlite3.connect(Store(args.db).path)
    try:
        rep = backtest.paper_report(conn)
    except sqlite3.OperationalError:
        rep = []
    if not rep:
        print("No paper-portfolio snapshots yet: every `investbot trends` run records that day's investable calls.")
        return 0
    for day, agg in rep:
        print(f"{day}: " + " · ".join(f"{v} {m * 100:+.1f}% (n={n})" for v, (m, n) in sorted(agg.items())))
    return 0


def cmd_trends_pdf(args) -> int:
    from .reports.trend_pdf import latest_trends_csv, write_pdf
    src = Path(args.csv) if args.csv else latest_trends_csv(Path(args.out))
    out = Path(args.pdf) if args.pdf else src.parent / "Improving_and_Deteriorating.pdf"
    import json
    meta_p = src.parent / "trends_meta.json"
    meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
    stale = meta.get("stale", True)
    if stale and not args.allow_stale:
        print(f"Refusing to build the PDF: the data is stale (latest results for the quarter ended {meta.get('latest', '?')}, "
              f"results up to {meta.get('due', '?')} already due; {meta.get('quarters_behind', '?')} quarter(s) behind)"
              if meta else "Refusing to build the PDF: no freshness information (re-run `investbot trends`).")
        print("Import the newer results first, or pass --allow-stale to build it anyway with a STALE warning on every page.")
        return 2
    print(f"PDF: {write_pdf(src, out, meta)}")
    return 0


def cmd_gaps(args) -> int:
    import csv
    from .nse.gaps import analyse
    g = analyse(Store(args.db).conn)
    m = lambda d: d.strftime("%b-%Y")
    print(f"Expected reporting periods: {m(g['first'])} .. latest due by {g['today']:%d-%b-%Y} "
          f"({len(g['periods'])} quarter-ends)\n")
    print(f"{'Quarter ended':<14}{'What it carries':<50}{'Companies':>10}{'Parsed':>8}  Status")
    for p in g["periods"]:
        st = "MISSING (no file covers it)" if p in g["missing_everywhere"] else \
             ("ok" if p["parsed"] >= p["companies"] * 0.95 else "listed, import in progress")
        print(f"{m(p['period']):<14}{p['kind']:<50}{p['companies']:>10,}{p['parsed']:>8,}  {st}")
    me = g["missing_everywhere"]
    if me:
        print(f"\nNo data at all for {len(me)} quarter-end(s): {m(me[0]['period'])} .. {m(me[-1]['period'])}. "
              "Export these from NSE (2025 onward: Corporate Filings > Integrated Filing > Financials).")
    cs = g["companies"]
    holes = sorted([c for c in cs if c["holes"]], key=lambda c: (-len(c["holes"]), c["company"]))
    stopped = [c for c in cs if c["stopped"]]
    late = [c for c in cs if c["starts_late"]]
    complete = [c for c in cs if not c["missing"]]
    print(f"\nWithin the loaded periods ({m(g['loaded'][0])} .. {m(g['loaded'][-1])}), {len(cs):,} companies:")
    print(f"  {len(complete):,} complete (every quarter since their first filing)")
    print(f"  {len(late):,} first filed after {m(g['loaded'][0])} (new listings): nothing expected before that, not a gap")
    print(f"  {len(stopped):,} stopped filing before {m(g['loaded'][-1])} (delisted, merged, suspended or late)")
    print(f"  {len(holes):,} with real holes (skipped a quarter, then filed again):")
    for c in holes[:args.top]:
        print(f"    {(c['symbol'] or '?'):<12} {c['company'][:40]:<40} missing {', '.join(m(d) for d in c['holes'])}")
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    path = out / "coverage_gaps.csv"
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["symbol", "company", "first_period", "last_period", "periods_present", "periods_expected",
                    "missing_periods", "listed_later"] + [m(p["period"]) for p in g["periods"]])
        for c in cs:
            have = set(c["missing"])
            w.writerow([c["symbol"], c["company"], c["first"], c["last"], c["present"], c["expected"],
                        " ".join(m(d) for d in c["missing"]), c["starts_late"]] +
                       ["" if p["period"] < c["first"] else ("MISSING" if p["period"] in have or p in me else "yes")
                        for p in g["periods"]])
    print(f"\nPer-company grid (every company x every expected quarter): {path}")
    return 0


def refresh_dashboard(db=None, quiet=False) -> Path | None:
    """Rebuild reports/dashboard.html from the database. Never lets a dashboard problem fail the real command."""
    try:
        from .reports.dashboard import write
        path = write(Store(db).path)
        if not quiet:
            print(f"Dashboard: {path}")
        return path
    except Exception as e:
        print(f"(dashboard not rebuilt: {type(e).__name__}: {e})")
        return None


def cmd_dashboard(args) -> int:
    path = refresh_dashboard(args.db)
    if path and args.open:
        import subprocess
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(path)], check=False)
    if path and getattr(args, "serve", False):
        from .reports.live import serve
        try:
            serve(Store(args.db).path, port=args.port, interval=args.interval)
        except KeyboardInterrupt:
            print("\nDashboard server stopped.")
        return 0
    if path and getattr(args, "watch", False):
        from .reports.live import watch
        try:
            watch(Store(args.db).path, interval=args.interval)
        except KeyboardInterrupt:
            print("\nLive tracking stopped.")
    return 0 if path else 1


def cmd_xbrl_inspect(args) -> int:
    from .nse.xbrl import parse_xbrl
    pf = parse_xbrl(Path(args.file).read_bytes())
    print(f"{pf.company_name} ({pf.symbol})")
    seen = set()
    for f in sorted(pf.facts, key=lambda f: (f.instant, f.start or "", f.end, f.element)):
        if f.dimensional or f.value is None or (f.element, f.start, f.end) in seen:
            continue
        seen.add((f.element, f.start, f.end))
        period = f"@{f.end}" if f.instant else f"{f.start}..{f.end}"
        print(f"  {period:<24} {f.element:<70} {f.value:>22,.2f}")
    return 0


def all_symbols(store) -> list[str]:
    """Every company in the database: NSE-imported plus any previously rated (watchlist / index runs)."""
    from .nse import store as nse_store
    nse_store.init(store.conn)
    from .nse import universe
    # one entry per company (renamed companies once, under their current symbol); merged / delisted companies
    # are kept here (their rating says NO SIGNAL: not tradable) but never ranked.
    nse = set(universe.symbols(store.conn))
    aliases = {a for c in universe.companies(store.conn).values() for a in c.aliases}
    rated = {r[0] for r in store.conn.execute("SELECT DISTINCT symbol FROM runs WHERE exchange='NSE'")}
    return sorted(nse | (rated - aliases))


def read_watchlist(path: str) -> list[str]:
    lines = Path(path).read_text().splitlines()
    return [l.split("#")[0].strip() for l in lines if l.split("#")[0].strip()]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="investbot", description="Buffett-style fundamental analysis for NSE/BSE stocks")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--exchange", default="NSE", choices=["NSE", "BSE"])
    common.add_argument("--db", default=None, help="SQLite path (default data/investbot.db)")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = argparse.ArgumentParser(add_help=False, parents=[common])
    run.add_argument("--fundamentals", default="nse", choices=["nse", "manual", "auto", "yfinance"],
                     help="nse = official XBRL filings you imported (default). yfinance/auto use Yahoo: not recommended")
    run.add_argument("--price-source", default="nse", choices=["nse", "manual", "groww", "kite", "yfinance"],
                     help="nse = NSE daily bhavcopy (default)")
    run.add_argument("--settings", default=None, help="settings TOML (default config/settings.toml)")
    run.add_argument("--mos", type=float, default=None, help="margin of safety override, e.g. 0.25")
    run.add_argument("--discount-rate", type=float, default=None)
    run.add_argument("--terminal-growth", type=float, default=None)
    run.add_argument("--refresh", action="store_true", help="ignore cached statements and refetch")
    run.add_argument("--out", default=str(PROJECT_ROOT / "reports"))
    run.add_argument("-v", "--verbose", action="store_true", help="print the reasons behind each signal")
    run.add_argument("--workers", type=int, default=3, help="parallel downloads (Yahoo); 1 = sequential")
    run.add_argument("--skip-fresh", action="store_true", help="skip companies already rated today on this model (resume)")

    a = sub.add_parser("analyze", parents=[run], help="analyze one or more symbols")
    a.add_argument("symbols", nargs="+")
    # NB: no set_defaults here: parent-parser actions are shared, a default set on rate-all leaks into analyze.
    sub.add_parser("rate-all", parents=[run], help="re-rate every company in the database (resumes if interrupted)")
    w = sub.add_parser("watchlist", parents=[run], help="analyze every symbol in a watchlist file")
    w.add_argument("--file", default=str(PROJECT_ROOT / "config" / "watchlist.txt"))
    ni = sub.add_parser("nse-ingest", parents=[common], help="load NSE results CSV(s) and fetch their XBRL files")
    ni.add_argument("csv", nargs="+", help="CSV exported from nseindia.com > Corporate Filings > Financial Results")
    ni.add_argument("--limit", type=int, default=None, help="only process this many pending filings (testing)")
    ni.add_argument("--delay", type=float, default=1.0, help="seconds between downloads (be polite to NSE)")
    ni.add_argument("--cache", default=str(PROJECT_ROOT / "data" / "xbrl"), help="where raw XBRL files are kept")
    ni.add_argument("--workers", type=int, default=2, help="parallel downloads from NSE (keep small: be polite)")
    cb = sub.add_parser("calibrate", parents=[common], help="rate the Nifty 50 and check the model is not lopsided")
    cb.add_argument("--file", default=str(PROJECT_ROOT / "config" / "nifty50.txt"))
    cb.add_argument("--out", default=str(PROJECT_ROOT / "reports"))
    dl = sub.add_parser("daily", parents=[common], help="daily update: new CSVs/filings only, re-rate affected companies")
    dl.add_argument("csv", nargs="*", help="CSV(s) to import (default: any new CF-FR*.csv in the usual folders)")
    dl.add_argument("--delay", type=float, default=1.0)
    dl.add_argument("--no-prices", action="store_true", help="skip the price refresh of already-valued companies")
    dl.add_argument("--out", default=str(PROJECT_ROOT / "reports"))
    nc = sub.add_parser("nse-coverage", parents=[common], help="which statement fields NSE XBRL gives for a symbol")
    nc.add_argument("symbol")
    tp = sub.add_parser("trends-pdf", help="PDF of improving and deteriorating companies (from the latest trends run)")
    tp.add_argument("--csv", help="trends.csv to use (default: the latest)")
    tp.add_argument("--pdf", help="output file")
    tp.add_argument("--out", default=str(PROJECT_ROOT / "reports"))
    tp.add_argument("--allow-stale", action="store_true",
                    help="build even when the data is more than a quarter behind (a STALE banner is printed on every page)")
    bt = sub.add_parser("backtest", parents=[common], help="point-in-time backtest: does the trend score predict returns?")
    bt.add_argument("--out", default=str(PROJECT_ROOT / "reports" / "backtest"))
    sub.add_parser("paper", parents=[common], help="how the recorded IMPROVING / DETERIORATING calls have done since")
    gp = sub.add_parser("gaps", parents=[common], help="which reporting periods are missing (overall and per company)")
    gp.add_argument("--top", type=int, default=25, help="companies with gaps to print")
    gp.add_argument("--out", default=str(PROJECT_ROOT / "reports"))
    sub.add_parser("backtest-v3", parents=[common], help="point-in-time backtest of the v3 ratings and threshold check")
    sub.add_parser("golden-freeze", parents=[common], help="freeze the golden companies' data to tests/golden (on purpose only)")
    db_ = sub.add_parser("dashboard", parents=[common], help="rebuild reports/dashboard.html (trend + rating + filters)")
    db_.add_argument("--open", action="store_true", help="open it in the browser")
    db_.add_argument("--watch", action="store_true",
                     help="keep running: live status every few seconds, data rebuilt when the database changes")
    db_.add_argument("--interval", type=float, default=5.0, help="seconds between live updates with --watch")
    db_.add_argument("--serve", action="store_true",
                     help="serve the live dashboard at http://127.0.0.1:PORT (use instead of an editor's live preview)")
    db_.add_argument("--port", type=int, default=8765)
    tr = sub.add_parser("trends", parents=[common], help="how companies are moving (all ingested filings)")
    tr.add_argument("symbols", nargs="*", help="one symbol = detailed view; none = every ingested company")
    tr.add_argument("--top", type=int, default=25, help="rows from each end of the table to print")
    tr.add_argument("--all", action="store_true", help="print every company")
    tr.add_argument("--out", default=str(PROJECT_ROOT / "reports"))
    xi = sub.add_parser("xbrl-inspect", help="list every numeric fact in one XBRL file (for mapping work)")
    xi.add_argument("file")
    h = sub.add_parser("history", parents=[common], help="show past runs for a symbol")
    h.add_argument("symbol")
    h.add_argument("--limit", type=int, default=30)
    return p


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv == ["menu"]:
        from .menu import main as menu_main
        return menu_main()
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "analyze":
            return run_symbols(args.symbols, args)
        if args.cmd == "watchlist":
            return run_symbols(read_watchlist(args.file), args)
        if args.cmd == "rate-all":
            args.skip_fresh = True
            return run_symbols(all_symbols(Store(args.db)), args)
        if args.cmd == "history":
            return cmd_history(args)
        if args.cmd == "backtest-v3":
            from .analysis.backtest import default_out
            from .v3 import backtest as VB
            st = Store(args.db)
            rows = VB.run(st.conn)
            summ = VB.summarise(rows)
            print(f"Report: {VB.write_report(rows, summ, default_out())}")
            print("Recommended thresholds:", summ["recommendation"] or "keep current (no candidate won on unseen dates)")
            return 0
        if args.cmd == "golden-freeze":
            from .v3 import golden
            print(f"Froze {len(golden.GOLDEN)} golden companies to {golden.freeze(Store(args.db).conn)}")
            return 0
        if args.cmd == "nse-ingest":
            return cmd_nse_ingest(args)
        if args.cmd == "nse-coverage":
            return cmd_nse_coverage(args)
        if args.cmd == "xbrl-inspect":
            return cmd_xbrl_inspect(args)
        if args.cmd == "trends":
            return cmd_trends(args)
        if args.cmd == "backtest":
            return cmd_backtest(args)
        if args.cmd == "paper":
            return cmd_paper(args)
        if args.cmd == "trends-pdf":
            return cmd_trends_pdf(args)
        if args.cmd == "gaps":
            return cmd_gaps(args)
        if args.cmd == "dashboard":
            return cmd_dashboard(args)
        if args.cmd == "daily":
            return cmd_daily(args)
        if args.cmd == "calibrate":
            return cmd_calibrate(args)
    except (ProviderError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
