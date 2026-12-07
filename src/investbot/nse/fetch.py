"""Polite downloader for the XBRL links in NSE's listing CSV. Files are cached on disk, so each is
fetched once; re-running an ingest only downloads what is new or previously failed."""
from __future__ import annotations

import os
import time
import urllib.error
import urllib.request
from pathlib import Path

# NSE's archive drops requests from clients that identify as bots (verified: honest UA times out, a
# browser UA gets HTTP 200). Whether to present a browser UA is the user's call under NSE's terms of
# use, so it is opt-in via NSE_USER_AGENT in .env; the default stays honest.
DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; investbot/0.1; personal research)"


class FetchError(RuntimeError):
    pass


def fetch(url: str, cache_dir: Path, delay: float = 1.0, retries: int = 2, expect: str = "xml") -> Path:
    """expect: "xml" (XBRL), "zip" or "csv": a response of the wrong kind (e.g. an HTML error page) is rejected."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / url.rsplit("/", 1)[-1]
    if path.exists() and path.stat().st_size > 0:
        return path
    last = None
    for attempt in range(retries + 1):
        time.sleep(delay * (attempt + 1))
        try:
            ua = os.environ.get("NSE_USER_AGENT") or DEFAULT_USER_AGENT
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/xml,*/*"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            ok = {"xml": data.lstrip().startswith(b"<"), "zip": data.startswith(b"PK"),
                  "csv": bool(data) and not data.lstrip()[:1] in (b"<", b"{")}[expect]
            if not ok:
                raise FetchError(f"response is not {expect.upper()} (got {data[:40]!r})")
            path.write_bytes(data)
            return path
        except (urllib.error.URLError, TimeoutError, FetchError) as e:
            last = e
            if isinstance(e, urllib.error.HTTPError) and e.code in (403, 404):
                break
    hint = "" if os.environ.get("NSE_USER_AGENT") else " (NSE drops non-browser clients; see NSE_USER_AGENT in .env.example)"
    raise FetchError(f"{url}: {last}{hint}")
