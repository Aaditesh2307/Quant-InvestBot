import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
from make_xbrl import LISTING_HEADER, annual_filing, listing_row  # noqa: E402

from investbot import cli  # noqa: E402
from investbot.nse.filings import parse_listing_csv  # noqa: E402
from investbot.nse.xbrl import parse_xbrl  # noqa: E402
from investbot.providers.nse_provider import NSEXBRLProvider  # noqa: E402

CR = 1e7


def test_reported_period_overrides_wrong_context_dates():
    pf = parse_xbrl(annual_filing())
    rev = {(f.start, f.end): f.value for f in pf.facts if f.element == "RevenueFromOperations" and not f.dimensional}
    assert rev[("2024-04-01", "2025-03-31")] == pytest.approx(1000 * CR)   # full year, despite Q-dates in context
    assert rev[("2025-01-01", "2025-03-31")] == pytest.approx(250 * CR)
    assert pf.symbol == "TESTCO"


def test_listing_csv_parsing(tmp_path):
    p = tmp_path / "l.csv"
    p.write_text(LISTING_HEADER + listing_row("https://x/INDAS_1_2_3.xml") + listing_row("https://x/-"), encoding="utf-8-sig")
    rows = parse_listing_csv(p)
    assert rows[0].fmt == "INDAS" and rows[0].consolidated and rows[0].period_ended == "2025-03-31"
    assert rows[1].xbrl_url is None


@pytest.fixture
def ingested(tmp_path):
    """Three annual filings ingested through the real CLI path (files pre-placed in the cache: no network)."""
    cache, db = tmp_path / "cache", tmp_path / "t.db"
    cache.mkdir()
    csv = LISTING_HEADER
    for i, fy in enumerate((2025, 2024, 2023)):
        name = f"INDAS_{fy}_1_1.xml"
        (cache / name).write_bytes(annual_filing(fy_end=f"{fy}-03-31", fy_start=f"{fy - 1}-04-01",
                                                 scale=1.1 ** -i, owners_zero=(fy == 2024)))
        csv += listing_row(f"https://nsearchives.example/{name}", period_ended=f"31-Mar-{fy}",
                           disseminated=f"20-May-{fy} 18:00:00")
    (tmp_path / "l.csv").write_text(csv, encoding="utf-8-sig")
    assert cli.main(["nse-ingest", str(tmp_path / "l.csv"), "--db", str(db), "--cache", str(cache), "--delay", "0"]) == 0
    return db


def test_provider_builds_annual_statements(ingested):
    f = NSEXBRLProvider(ingested).get_fundamentals("TESTCO")
    assert [a.period_end.year for a in f.annuals] == [2025, 2024, 2023]
    a = f.annuals[0]
    assert a.revenue == pytest.approx(1000 * CR)                        # dimensional 999 cr ignored
    assert a.net_income == pytest.approx(130 * CR)
    assert a.shares_outstanding == pytest.approx(1e8)                   # 20 cr paid-up / Rs 2 face value
    assert a.common_equity == pytest.approx(580 * CR)
    assert a.total_debt == pytest.approx(100 * CR)                      # non-current + current
    assert a.capex == pytest.approx(50 * CR)                            # PP&E + intangibles
    assert a.cash_and_investments == pytest.approx(100 * CR)
    assert a.change_in_working_capital == pytest.approx(-10 * CR)       # -8 -6 +4
    assert a.unusual_items == pytest.approx(-20 * CR * (1 - 45 / 180))  # after-tax exceptional loss
    assert a.ebit == pytest.approx(205 * CR) and a.operating_income == pytest.approx(185 * CR)
    assert a.filed_at.startswith("2025-05-20")
    assert f.company_type == "non_financial"


def test_owners_profit_zero_is_repaired_and_noted(ingested):
    f = NSEXBRLProvider(ingested).get_fundamentals("TESTCO")
    fy24 = f.annuals[1]
    assert fy24.net_income == pytest.approx((135 - 5) * CR / 1.1)       # total - minority, not 0
    assert any("owners' profit filed as 0" in n for n in f.notes)


def test_end_to_end_analysis_from_nse(ingested, tmp_path):
    rc = cli.main(["analyze", "TESTCO", "--fundamentals", "nse", "--price-source", "manual", "--db", str(ingested),
                   "--out", str(tmp_path / "out")])
    # model v3: the company is still checked and typed, then rated NOT RATED with the rule that fired, not a crash
    assert rc == 0
    import json
    import sqlite3
    row = sqlite3.connect(ingested).execute("SELECT signal, status, payload FROM runs").fetchone()
    # the fixture's filings are from 2025, so rule 1 (stale data) fires before rule 2 (no price): the order is the design
    assert row[0] == "NOT RATED" and row[1] in ("data", "untradable")
    assert json.loads(row[2])["v3"]["rule"] in ("1", "2")


def test_missing_symbol_message(tmp_path):
    from investbot.providers.base import ProviderError
    with pytest.raises(ProviderError, match="nse-ingest"):
        NSEXBRLProvider(tmp_path / "empty.db").get_fundamentals("NOPE")


def test_owners_profit_above_total_is_kept():
    """PNB: owners' profit includes associates' share, so it can exceed total profit. Must not be 'repaired'."""
    from datetime import date
    from investbot.providers.nse_provider import _owners_profit
    notes = []
    d = {"net_income_total": 12797 * CR, "net_income_parent": 13491 * CR, "net_income_minority": None}
    assert _owners_profit(d, True, date(2025, 3, 31), notes) == pytest.approx(13491 * CR) and not notes
    d0 = {"net_income_total": 939 * CR, "net_income_parent": 0.0, "net_income_minority": 0.0}
    assert _owners_profit(d0, True, date(2024, 12, 31), notes) == pytest.approx(939 * CR) and notes


def test_dashboard_covers_every_ingested_company_and_never_touches_main_dashboard(ingested):
    import json
    import re
    from investbot.reports import dashboard
    main = dashboard.DEFAULT_PATH
    before = main.stat().st_mtime if main.exists() else None
    out = dashboard.write(ingested)
    assert out.parent == ingested.parent and out != main
    assert (main.stat().st_mtime if main.exists() else None) == before
    d = dashboard.load_data(out)
    assert out.with_name(out.stem + "-live.js").exists()   # live status written beside the page
    assert [c["s"] for c in d["companies"]] == ["TESTCO"]
    c = d["companies"][0]
    assert c["yrs"] == 3 and c["bsn"] == 3 and c["v"] in dashboard.__dict__.get("TRENDS", c["v"])
    assert c["ad"] is not None   # three balance-sheet dates -> asset direction known


def test_trend_balance_sheet_direction_from_annual_filings(ingested):
    import sqlite3
    from investbot.analysis.trends import build
    from investbot.nse import series
    t = build(series.load(sqlite3.connect(ingested), "TESTCO"))
    assert len([s for s in t.snapshots if s.assets]) == 3
    assert "assets" in t.compare and "bs_span" in t.compare


def test_owners_line_missing_with_minority_is_repaired_not_crash():
    """NMDC / GALAPREC / SHILPAMED / SPAL Q3 FY25: total profit and minority filed, owners' line absent."""
    from datetime import date
    from investbot.providers.nse_provider import _owners_profit
    notes = []
    d = {"net_income_total": 100 * CR, "net_income_parent": None, "net_income_minority": 4 * CR}
    assert _owners_profit(d, True, date(2024, 12, 31), notes) == pytest.approx(96 * CR)
    assert "not filed" in notes[0]


def test_daily_update_is_incremental(tmp_path, monkeypatch):
    """Day 1 imports two years; day 2's one-day CSV adds one filing: only that filing is downloaded, the day-1 CSV
    is skipped, and only the affected company is re-rated."""
    from investbot.storage import Store
    cache, db = tmp_path / "cache", tmp_path / "t.db"
    cache.mkdir()
    day1 = LISTING_HEADER
    for i, fy in enumerate((2024, 2023)):
        name = f"INDAS_{fy}_1_1.xml"
        (cache / name).write_bytes(annual_filing(fy_end=f"{fy}-03-31", fy_start=f"{fy - 1}-04-01", scale=1.1 ** -(i + 1)))
        day1 += listing_row(f"https://nsearchives.example/{name}", period_ended=f"31-Mar-{fy}",
                            disseminated=f"20-May-{fy} 18:00:00")
    (tmp_path / "CF-FR-day1.csv").write_text(day1, encoding="utf-8-sig")
    r1 = cli.ingest([tmp_path / "CF-FR-day1.csv"], Store(db), delay=0, cache=cache, skip_imported=True)
    assert r1["parsed"] == 2 and r1["symbols"] == ["TESTCO"]

    (cache / "INDAS_2025_1_1.xml").write_bytes(annual_filing(fy_end="2025-03-31", fy_start="2024-04-01"))
    day2 = LISTING_HEADER + listing_row("https://nsearchives.example/INDAS_2025_1_1.xml", period_ended="31-Mar-2025",
                                        disseminated="20-May-2025 18:00:00")
    (tmp_path / "CF-FR-day2.csv").write_text(day2, encoding="utf-8-sig")
    fetched = []
    import investbot.nse.fetch as fetch_mod
    real = fetch_mod.fetch
    monkeypatch.setattr(fetch_mod, "fetch", lambda url, *a, **k: (fetched.append(url), real(url, *a, **k))[1])
    r2 = cli.ingest([tmp_path / "CF-FR-day1.csv", tmp_path / "CF-FR-day2.csv"], Store(db), delay=0, cache=cache,
                    skip_imported=True)
    assert r2["skipped_csvs"] == [str(tmp_path / "CF-FR-day1.csv")]
    assert fetched == ["https://nsearchives.example/INDAS_2025_1_1.xml"]   # nothing from day 1 re-downloaded
    assert r2["new_filings"] == 1 and r2["symbols"] == ["TESTCO"]
    assert len(NSEXBRLProvider(db).get_fundamentals("TESTCO").annuals) == 3
