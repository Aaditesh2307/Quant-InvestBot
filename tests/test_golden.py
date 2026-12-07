"""Golden cases from the v3 design (each company that exposed a v2 bug), on frozen fixtures
(tests/golden/fixtures.json.gz, refreeze with `investbot golden-freeze` only on purpose).

When a rating looks wrong: add the company here with the output it should give, watch the test fail, then fix
the general rule (Principles 1-4) until it passes - never a per-company patch."""
import pytest

from investbot.analysis import trends
from investbot.config import load_settings
from investbot.nse import series, universe
from investbot.v3 import engine, golden, value


@pytest.fixture(scope="module")
def frozen(tmp_path_factory):
    ref = tmp_path_factory.mktemp("ref")
    mp = pytest.MonkeyPatch()
    mp.setattr(universe, "REF", ref)
    universe._cache.clear()
    conn, act, today = golden.load(ref)
    yield conn, act, today
    mp.undo()
    universe._cache.clear()


def rate(frozen, sym):
    conn, act, today = frozen
    return engine.analyze(conn, sym, None, None, load_settings(), today=today, act=act)


def trend(frozen, sym, as_of=None):
    return trends.build(series.load(frozen[0], sym, as_of=as_of))


# ---- the design's worked examples (Principle 4 and the lender formula)
@pytest.mark.parametrize("ronic,expected", [(0.40, 2000), (0.20, 1500), (0.12, 833.3), (0.08, 0.0)])
def test_value_driver_table(ronic, expected):
    assert value.steady_state_value(100, 0.08, ronic, 0.12) == pytest.approx(expected, abs=0.5)


def test_justified_price_to_book_example():
    assert value.justified_pb(0.15, 0.08, 0.12) == pytest.approx(1.75)
    assert value.justified_pb(0.10, 0.08, 0.12) == pytest.approx(0.5)


# ---- golden companies
def test_accelya_shrinking_high_return_payer(frozen):
    r = rate(frozen, "ACCELYA")
    v = r["v3"]
    assert v["type"] == "operating"
    lo, hi = v["values"]["25"], v["values"]["75"]
    assert 650 <= lo and hi <= 1100, (lo, hi)            # design: roughly Rs 650-1,050
    assert any("Dividends above profit" in f for f in v["red_flags"])
    # Design conflict: its golden table says Hold, its rulebook says any red flag -> Avoid. The rulebook wins here.
    assert r["decision"]["signal"] == "AVOID" and r["decision"]["rule"] == "4"


def test_coal_india_restated_and_cyclical(frozen):
    t = trend(frozen, "COALINDIA")
    assert "restated" in [f[0] for f in t.flags]
    assert not any(w != 0 and txt.startswith("Revenue") for w, txt in t.signals), "old-basis +46% must not be scored"
    r = rate(frozen, "COALINDIA")
    assert r["v3"]["type"] == "cyclical"
    assert r["v3"]["model"]["base_note"].startswith("normalised")
    assert "2026-03-31" in r["v3"]["dq"]["restated_years"]


def test_groww_young_broker(frozen):
    r = rate(frozen, "GROWW")
    assert r["decision"]["signal"] == "NOT RATED" and r["decision"]["rule"] == "3"
    assert r["v3"]["plain_line"]                           # the growth the price implies is still shown
    assert r["v3"]["type"].startswith("financial")
    names = [c["name"] for c in r["quality"]["checks"]]
    assert "FCF conversion (avg)" not in names              # cash check skipped for a broker


def test_pfc_lender_and_unit_error(frozen):
    t = trend(frozen, "PFC")
    assert t.lender and "unit-repaired" in [f[0] for f in t.flags]
    assert not any(txt.startswith("Operating margin") for _, txt in t.signals)   # no 98% "margin"
    assert abs(t.compare.get("revenue") or 0) < 1.0                                # no +11,269%
    assert rate(frozen, "PFC")["v3"]["type"] == "lender"


def test_webelsolar_small_base_not_scored(frozen):
    t = trend(frozen, "WEBELSOLAR", as_of="2025-03-31")     # the review's data: revenue Rs 147 cr vs Rs 0.5 cr
    assert "small-base" in [f[0] for f in t.flags]
    assert not any(w != 0 and txt.startswith("Revenue") for w, txt in t.signals)


def test_tega_acquisition_flagged(frozen):
    t = trend(frozen, "TEGA")
    assert "acquisition" in [f[0] for f in t.flags]
    assert rate(frozen, "TEGA")["decision"]["signal"] != "BUY"


def test_pateleng_not_buy(frozen):
    assert rate(frozen, "PATELENG")["decision"]["signal"] != "BUY"


def test_jindrill_unusual_base_flagged(frozen):
    t = trend(frozen, "JINDRILL", as_of="2025-12-31")
    assert "unusual-base" in [f[0] for f in t.flags]


@pytest.mark.parametrize("sym", ["HDFC", "IWEL"])
def test_merged_and_delisted_not_rated(frozen, sym):
    d = rate(frozen, sym)["decision"]
    assert d["signal"] == "NOT RATED" and d["rule"] in ("1", "2")


def test_welspun_renamed_is_one_company(frozen):
    a, b = rate(frozen, "WELSPUNIND"), rate(frozen, "WELSPUNLIV")
    assert a["company"]["symbol"] == b["company"]["symbol"] == "WELSPUNLIV"
    assert a["decision"]["signal"] == b["decision"]["signal"]
