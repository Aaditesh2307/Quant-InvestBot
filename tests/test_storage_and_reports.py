from conftest import NOW, make_company, quote

from investbot.analysis import analyze
from investbot.models import CompanyFundamentals
from investbot.reports import write_report
from investbot.storage import Store


def test_fundamentals_roundtrip_and_new_filing_detection(tmp_path):
    store = Store(tmp_path / "t.db")
    c = make_company()
    assert store.save_fundamentals(c) is None
    loaded = store.cached_fundamentals("TESTCO", "NSE", "test", max_age_days=10_000)
    assert loaded.to_dict() == c.to_dict()
    newer = CompanyFundamentals.from_dict(c.to_dict())
    newer.annuals = newer.annuals[1:]           # simulate a different latest period
    assert store.save_fundamentals(newer) == c.annuals[0].period_end.isoformat()


def test_run_saved_and_report_written(tmp_path, settings):
    store = Store(tmp_path / "t.db")
    r = analyze(make_company(), quote(500), settings, NOW)
    path = write_report(r, tmp_path / "out")
    store.save_run(r, str(path))
    assert store.last_run("TESTCO", "NSE")["signal"] == r["decision"]["signal"]
    html = path.read_text()
    assert "TESTCO" in html and "Owner earnings" in html and "not investment advice" in html
    r2 = analyze(make_company(), quote(400), settings, NOW)
    md = write_report(r2, tmp_path / "out2", store.last_run("TESTCO", "NSE")).with_suffix(".md").read_text()
    assert "Change since last run" in md


def test_company_page_is_built_from_the_database(tmp_path, settings):
    """One dynamic page: /api/company/<SYM> builds the report from the latest run; no file per company."""
    from investbot.reports import company
    store = Store(tmp_path / "t.db")
    store.save_run(analyze(make_company(), quote(500), settings, NOW), None)
    code, body = company.payload(tmp_path / "t.db", "testco")
    assert code == 200 and body["symbol"] == "TESTCO" and body["rating"] and len(body["history"]) == 1
    assert body["rating"][0][0] == "h1"
    code, body = company.payload(tmp_path / "t.db", "NOPE")
    assert code == 404
    page = company.write_page(tmp_path)
    assert "api/company/" in page.read_text() and not list(tmp_path.glob("TESTCO*"))
