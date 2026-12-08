"""Live tracking for the dashboard.

The dashboard is a local file (file://), so it cannot query the database. Instead three files sit side by side:
  dashboard.html          the page (rarely changes)
  dashboard-data.js       every company's data (rebuilt after imports / ratings, and periodically during them)
  dashboard-live.js       a tiny status file (job progress, filing counts, data version), rewritten every few seconds

The page polls the live file (script-tag injection works on file://) and reloads the data file in place only
when its version changes: filters, scroll position and the open detail panel are kept.

Status is derived from the database itself (filings pending/parsed, recent download rate), so even a job started
by an older version of the code is tracked, plus whatever a running job reports through Progress.
Nothing here may ever fail the real work: every write swallows its errors."""
from __future__ import annotations

import json

import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _paths(db_path: Path):
    from .dashboard import out_paths
    return out_paths(db_path)


def _job_file(db_path: Path) -> Path:
    return Path(db_path).with_name(Path(db_path).stem + "-job.json")


def _atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def status(db_path: Path) -> dict:
    db_path = Path(db_path)
    now = datetime.now(timezone.utc)
    out = {"at": now.isoformat(timespec="seconds"), "filings": {}, "rate_per_min": 0.0, "eta_min": None,
           "rated_today": 0, "job": None, "data_v": None}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        out["filings"] = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM nse_filings GROUP BY 1")}
        since = (now - timedelta(minutes=5)).isoformat()
        n5 = conn.execute("SELECT COUNT(*) FROM nse_filings WHERE status IN ('ok','error') AND fetched_at >= ?",
                          (since,)).fetchone()[0]
        out["rate_per_min"] = round(n5 / 5, 1)
        pend = out["filings"].get("pending", 0)
        if pend and n5:
            out["eta_min"] = round(pend / (n5 / 5))
        last = conn.execute("SELECT MAX(fetched_at) FROM nse_filings").fetchone()[0]
        out["last_filing_at"] = last
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        try:
            out["rated_today"] = conn.execute("SELECT COUNT(DISTINCT symbol) FROM runs WHERE run_at >= ?",
                                              (midnight.isoformat(),)).fetchone()[0]
        except sqlite3.Error:
            pass
        conn.close()
    except sqlite3.Error as e:
        out["error"] = str(e)
    jf = _job_file(db_path)
    if jf.exists():
        try:
            out["job"] = json.loads(jf.read_text())
        except (OSError, ValueError):
            pass
    _, data_js, _ = _paths(db_path)
    if data_js.exists():
        out["data_v"] = str(data_js.stat().st_mtime_ns)
    return out


def write_live(db_path: Path) -> None:
    try:
        _, _, live_js = _paths(db_path)
        live_js.parent.mkdir(parents=True, exist_ok=True)
        _atomic(live_js, "window.__ibLive&&window.__ibLive(" + json.dumps(status(db_path), separators=(",", ":")) + ");")
    except Exception:
        pass


class Progress:
    """Report a long job's progress to the dashboard: live file every `every` seconds, full data rebuild every
    `rebuild_every` seconds (so new ratings / trends appear while the job is still running)."""

    def __init__(self, name: str, total: int, db_path, every: float = 2.0, rebuild_every: float = 300.0):
        self.db = Path(db_path)
        self.every, self.rebuild_every = every, rebuild_every
        self.started = time.time()
        self.last = self.last_rebuild = 0.0
        self.job = {"name": name, "total": total, "done": 0, "ok": 0, "errors": 0, "note": "",
                    "started": datetime.now(timezone.utc).isoformat(timespec="seconds"), "finished": False}
        self.last_rebuild = time.time()
        self._write(force=True)

    def update(self, done: int, ok: int | None = None, errors: int | None = None, note: str = "") -> None:
        self.job.update(done=done, note=note or self.job["note"])
        if ok is not None:
            self.job["ok"] = ok
        if errors is not None:
            self.job["errors"] = errors
        self._write()

    def finish(self, note: str = "") -> None:
        self.job.update(finished=True, done=self.job["total"] if not self.job["errors"] else self.job["done"],
                        note=note)
        self._write(force=True)

    def _write(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.last < self.every:
            return
        self.last = now
        try:
            el = max(now - self.started, 1e-6)
            d = self.job["done"]
            self.job["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.job["per_min"] = round(d / el * 60, 1)
            self.job["eta_min"] = round((self.job["total"] - d) / (d / el) / 60, 1) if d and not self.job["finished"] else None
            _atomic(_job_file(self.db), json.dumps(self.job))
            if not self.job["finished"] and now - self.last_rebuild >= self.rebuild_every:
                self.last_rebuild = now
                from .dashboard import write
                write(self.db)  # also writes the live file
            else:
                write_live(self.db)
        except Exception:
            pass


def watch(db_path, interval: float = 5.0, rebuild_every: float = 120.0, quiet: bool = False) -> None:
    """Keep the live file (and, when the database changed, the data file) fresh: for jobs that do not report
    progress themselves, e.g. an import started before this feature existed. Ctrl-C to stop."""
    from .dashboard import write
    db_path = Path(db_path)
    last_sig, last_build = None, 0.0
    if not quiet:
        print(f"Live tracking on: updating the dashboard's status every {interval:g}s "
              f"(data rebuilt at most every {rebuild_every:g}s when it changed). Ctrl-C to stop.", flush=True)
    while True:
        s = status(db_path)
        sig = (json.dumps(s["filings"], sort_keys=True), s["rated_today"])
        if sig != last_sig and time.time() - last_build >= rebuild_every:
            try:
                write(db_path)
                last_build, last_sig = time.time(), sig
            except Exception as e:  # keep watching
                print(f"(rebuild failed: {e})", flush=True)
        else:
            write_live(db_path)
        time.sleep(interval)


def serve(db_path, port: int = 8765, interval: float = 5.0, open_browser: bool = True) -> None:
    """Serve the dashboard on http://127.0.0.1:<port>/ and keep it live. Use this instead of an editor's
    live-preview: those reload the whole page on every file change (i.e. every few seconds while a job runs),
    ignoring the dashboard's own refresh interval. Here the page polls at the interval you pick, and the status is
    computed on each request. Bound to localhost only."""
    import functools
    import http.server
    import threading

    from .dashboard import out_paths, write
    db_path = Path(db_path)
    page, _, live_js = out_paths(db_path)
    write(db_path)
    from .company import write_page
    write_page(page.parent)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", ""):
                self.send_response(302)
                self.send_header("Location", "/" + page.name)
                self.end_headers()
                return
            if path.startswith("/api/"):     # company pages: built on request from the database
                from urllib.parse import unquote
                from .company import payload, symbols
                try:
                    if path == "/api/symbols":
                        code, data = 200, symbols(db_path)
                    elif path.startswith("/api/company/"):
                        code, data = payload(db_path, unquote(path[len("/api/company/"):]))
                    else:
                        code, data = 404, {"error": "unknown endpoint"}
                except Exception as e:
                    code, data = 500, {"error": f"{type(e).__name__}: {e}"}
                body = json.dumps(data, default=str, separators=(",", ":")).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/" + live_js.name:   # always fresh, straight from the database
                body = ("window.__ibLive&&window.__ibLive(" + json.dumps(status(db_path), separators=(",", ":")) + ");").encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def log_message(self, *a):  # quiet
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Handler, directory=str(page.parent)))
    threading.Thread(target=watch, args=(db_path, interval), kwargs={"quiet": True}, daemon=True).start()
    url = f"http://127.0.0.1:{port}/{page.name}"
    print(f"Dashboard: {url}  (live; Ctrl-C to stop)", flush=True)
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
