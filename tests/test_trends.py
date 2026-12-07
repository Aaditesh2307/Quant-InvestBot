from collections import defaultdict

import pytest

from investbot.analysis.trends import build
from investbot.nse.series import Series

CR = 1e7


def series(durations: dict, instants: dict, consolidated=False) -> Series:
    """durations: {(start, end): {element: crore}}, instants: {date: {element: crore}}"""
    dur, inst = defaultdict(list), defaultdict(list)
    for (s, e), facts in durations.items():
        for el, v in facts.items():
            dur[(el, s, e)].append(("2025-01-01", v * CR))
    for e, facts in instants.items():
        for el, v in facts.items():
            inst[(el, e)].append(("2025-01-01", v * CR))
    return Series("TEST", "Test Ltd", "INDAS", consolidated, {"u": {"period_ended": "2024-12-31", "disseminated": "x"}},
                  dur, inst)


def pl(rev, ni):
    return {"RevenueFromOperations": rev, "ProfitLossForPeriod": ni}


def bs(assets, liab, debt):
    return {"Assets": assets, "Liabilities": liab, "Equity": assets - liab, "BorrowingsNoncurrent": debt}


def test_q3_compared_with_average_of_earlier_quarters():
    # 9M = 330 (Q1+Q2 = 200 -> avg 100), Q3 = 130: +30% sequential
    t = build(series({("2024-10-01", "2024-12-31"): pl(130, 13), ("2024-04-01", "2024-12-31"): pl(330, 33)}, {}))
    assert t.compare["revenue"] == pytest.approx(0.30)
    assert "previous 2 quarter" in t.compare["against"] and t.verdict == "IMPROVING"


def test_quarter_derived_from_year_minus_nine_months():
    t = build(series({("2024-01-01", "2024-12-31"): pl(400, 40), ("2024-01-01", "2024-09-30"): pl(300, 30)}, {}))
    q = [p for p in t.periods if p.kind == "Q"]
    assert len(q) == 1 and q[0].derived and q[0].revenue == pytest.approx(100 * CR)


def test_assets_up_liabilities_down_is_improving():
    t = build(series({}, {"2024-09-30": bs(1200, 300, 50), "2024-03-31": bs(1000, 400, 150)}))
    assert t.compare["assets"] == pytest.approx(0.2) and t.compare["liabilities"] == pytest.approx(-0.25)
    # v2 weights: balance-sheet moves alone (no P&L in this fixture) are positive but cannot make a company
    # IMPROVING; profit and cash carry more weight (review finding: equal weights over-counted balance-sheet wiggles).
    assert any(s > 0 and "while liabilities" in x for s, x in t.signals)
    assert t.score > 0 and t.verdict in ("STABLE", "IMPROVING")


def test_liabilities_outgrowing_assets_and_loss_swing_is_deteriorating():
    t = build(series({("2024-10-01", "2024-12-31"): pl(90, -5), ("2024-04-01", "2024-12-31"): pl(290, 15)},
                     {"2024-12-31": bs(1000, 900, 600), "2024-03-31": bs(900, 600, 300)}))
    assert t.verdict == "DETERIORATING"
    assert any("loss" in txt.lower() for _, txt in t.signals)


def test_same_quarter_last_year_preferred_over_sequential():
    t = build(series({("2024-10-01", "2024-12-31"): pl(120, 12), ("2023-10-01", "2023-12-31"): pl(100, 10),
                      ("2024-04-01", "2024-12-31"): pl(300, 30)}, {}))
    assert t.compare["against"].startswith("the same quarter") and t.compare["revenue"] == pytest.approx(0.2)
