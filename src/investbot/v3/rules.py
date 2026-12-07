"""Principle 5: an ordered rulebook that can say "not rated". The first rule that fires sets the rating, and the
rating carries the rule's number, so a wrong rating points straight at the rule (or, if the rule is right, at the
inputs from Principles 1-4).

v2 blended everything into one verdict, so a weak input could still produce a strong label: Accelya got BUY next
to "confidence low"; Groww got "overvalued" with a -760.8% margin of safety on one year of data."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache

from ..config import PROJECT_ROOT

RULES = {
    1: "Data confidence too low, or data stale",
    2: "Not tradable: not traded in 30 days, or below the minimum market cap or daily traded value",
    3: "Fewer than 3 annual periods",
    4: "Red flag",
    "4b": "No valuation method applies",
    5: "Price at or below the value at the conservative growth, quality and trend pass",
    6: "Price at or above the value at the optimistic growth",
    7: "Price at or below the value at the middle growth, but quality or trend fails",
    8: "Everything else",
}
CONF_RANK = {"low": 0, "medium": 1, "high": 2}


@lru_cache(maxsize=1)
def config() -> dict:
    with open(PROJECT_ROOT / "config" / "rating_rules.toml", "rb") as fh:
        return tomllib.load(fh)


@dataclass
class Decision:
    rating: str                  # BUY / WATCH / HOLD / EXPENSIVE / AVOID / NOT RATED
    rule: object                 # rule number
    reason: str
    detail: str = ""             # "data" / "untradable" / "history" / "method" for NOT RATED
    reasons: list = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.rating}: {self.detail}" if self.detail else self.rating


def red_flags(f, x, bt, price: float | None, trend, conn=None, sr=None, today: date | None = None) -> tuple[list[str], list[str]]:
    """(flags that fired, flags that could not be checked)."""
    rf = config()["red_flags"]
    a = f.annuals
    fired, unchecked = [], ["promoter pledge (shareholding data not downloaded)"]
    if rf.get("negative_equity") and x.equity is not None and x.equity < 0:
        fired.append(f"Negative equity: Rs {x.equity / 1e7:,.0f} cr ({x.bs_date})")
    if rf.get("profit_to_loss") and len(a) >= 2 and a[0].net_income is not None and a[1].net_income is not None \
            and a[0].net_income < 0 < a[1].net_income:
        fired.append(f"Swung to a loss: Rs {a[0].net_income / 1e7:,.0f} cr in the year to {a[0].period_end} after "
                     f"Rs {a[1].net_income / 1e7:,.0f} cr profit")
    n = rf.get("dividend_payout_years", 2)
    yrs = a[:n + 1]
    if len(yrs) >= n + 1 and all(y.dividends_paid and y.net_income and y.net_income > 0
                                 and y.dividends_paid > rf["dividend_payout_above"] * y.net_income for y in yrs[:n]):
        c0, cn = yrs[0].cash_and_investments, yrs[n].cash_and_investments
        if c0 is not None and cn is not None and c0 < cn:
            pays = ", ".join(f"{y.dividends_paid / y.net_income:.0%}" for y in yrs[:n])
            fired.append(f"Dividends above profit {n} years running ({pays} of profit) while cash fell "
                         f"Rs {cn / 1e7:,.0f} cr -> Rs {c0 / 1e7:,.0f} cr: paid from the balance sheet")
    if bt.type in ("operating", "cyclical"):
        k, lim = rf["cash_conversion_years"], rf["cash_conversion_below"]
        ys = a[:k]
        if len(ys) == k and all(y.net_income and y.net_income > 0 and y.operating_cash_flow is not None
                                and y.operating_cash_flow < lim * y.net_income for y in ys):
            fired.append(f"Profit not turning into cash {k} years running (operating cash flow "
                         + ", ".join(f"{y.operating_cash_flow / y.net_income:.0%}" for y in ys) + " of profit)")
    if rf.get("cheap_book_falling_revenue") and price and x.equity and x.equity > 0 and x.shares:
        pb = price / (x.equity / x.shares)
        rev = [v for _, v in x.revenues if v]
        falling = len(rev) >= 2 and rev[0] < rev[1]
        if pb < 1 and falling:
            fired.append(f"Cheap on book value ({pb:.2f}x book) while revenue is falling "
                         f"(Rs {rev[1] / 1e7:,.0f} cr -> Rs {rev[0] / 1e7:,.0f} cr): book value is not the yardstick")
    if conn is not None and sr is not None:
        since = ((today or date.today()) - timedelta(days=30 * rf["auditor_months"])).isoformat()
        urls = [u for u, fl in sr.filings.items() if (fl["disseminated"] or "")[:10] >= since]
        if urls:
            got = conn.execute(
                f"SELECT DISTINCT text FROM xbrl_facts WHERE xbrl_url IN ({','.join('?' * len(urls))}) AND element IN "
                "('OpinionOfAuditors','TypeOfAuditQualification')", urls).fetchall()
            bad = sorted({t[0] for t in got if t[0] and any(w in t[0] for w in ("Qualified", "Adverse", "Disclaimer"))})
            if bad:
                fired.append(f"Auditor's opinion in the last {rf['auditor_months']} months: {', '.join(bad).lower()}")
    return fired, unchecked


def decide(*, dq, tradable: tuple[bool, str], young: bool, flags: list, model_error: str | None, price: float | None,
           values: dict, quality: dict, trend_verdict: str | None, implied_line: str = "") -> Decision:
    c = config()["rules"]
    if dq.stale or CONF_RANK[dq.confidence] < CONF_RANK[c["min_confidence"]]:
        why = "data stale" if dq.stale else f"data confidence {dq.confidence} ({dq.score:.0f}/100)"
        return Decision("NOT RATED", 1, f"{why}: " + "; ".join(dq.summary()[:4]), "data")
    ok, why = tradable
    if not ok:
        return Decision("NOT RATED", 2, why, "untradable")
    if young:
        return Decision("NOT RATED", 3, "fewer than 3 annual periods of results. " + implied_line, "history")
    if flags:
        return Decision("AVOID", 4, flags[0], reasons=flags[1:])
    if model_error or not values or price is None:
        return Decision("NOT RATED", "4b", model_error or "no price", "method")
    buy_v, exp_v, watch_v = values[c["buy_percentile"]], values[c["expensive_percentile"]], values[c["watch_percentile"]]
    q = quality.get("score")
    q_ok = q is not None and (quality.get("coverage") or 0) >= c["min_check_coverage"] and q >= c["min_quality"] \
        and not quality.get("critical_failures")
    t_ok = trend_verdict != "DETERIORATING"
    fails = []
    if not q_ok:
        fails.append(f"quality {q:.0%} below {c['min_quality']:.0%}" if q is not None and q < c["min_quality"]
                     else ("critical check failed: " + ", ".join(quality.get("critical_failures") or []))
                     if quality.get("critical_failures") else "too few quality checks could be judged")
    if not t_ok:
        fails.append("business trend deteriorating")
    if price <= buy_v and q_ok and t_ok:
        return Decision("BUY", 5, f"price Rs {price:,.2f} <= Rs {buy_v:,.2f}, the value at {c['buy_percentile']}th-percentile "
                                  f"growth ({(buy_v - price) / buy_v:.0%} margin of safety); quality {q:.0%}")
    if price >= exp_v:
        return Decision("EXPENSIVE", 6, f"price Rs {price:,.2f} >= Rs {exp_v:,.2f}, the value at {c['expensive_percentile']}th-"
                                        f"percentile growth. {implied_line}")
    if price <= watch_v and fails:
        return Decision("WATCH", 7, f"price Rs {price:,.2f} <= Rs {watch_v:,.2f} (value at median growth) but " + "; ".join(fails))
    return Decision("HOLD", 8, f"price Rs {price:,.2f} within the value range" + (f"; {'; '.join(fails)}" if fails else ""))
