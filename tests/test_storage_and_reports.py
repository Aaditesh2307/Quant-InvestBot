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
