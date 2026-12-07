"""Principle 2: decide what kind of business a company is, so each kind gets a method and checklist that fit it.

v2 read every company with one formula: "profit before interest" gave PFC a 98% margin (interest is a lender's
main cost), Groww's client money made its cash conversion -57%, Coal India's peak year was valued as permanent,
and Groww's one year of results produced a Rs 28 fair value.

Order: the hand override file wins; then rules from the numbers (they catch what labels miss); then the NSE
industry label; otherwise "operating". "young" (fewer than 3 annual periods) is a separate marker: a young
company keeps its business type for its checklist but gets no fair value (only the growth its price implies)."""
from __future__ import annotations

import statistics
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache

from ..config import PROJECT_ROOT

TYPES = ("lender", "financial", "cyclical", "holding", "operating")
METHOD = {
    "lender": "Equity value from sustainable return on equity (justified price-to-book)",
    "financial": "Earnings-based value driver on return on equity",
    "cyclical": "Value driver on normalised earnings (average operating margin x current revenue)",
    "holding": "Net asset value of holdings (not available offline: not rated)",
    "operating": "Value driver on trailing-12-month after-tax operating profit",
}
# quality checks each type skips (names as in analysis/quality.py) and why
SKIP = {
    "lender": {"Debt / equity", "FCF conversion (avg)", "Operating-margin stability (CV)", "Operating-margin direction",
               "ROCE (avg)", "Interest coverage", "Owner earnings positive every year"},
    "financial": {"Debt / equity", "FCF conversion (avg)", "Owner earnings positive every year", "Interest coverage"},
    "cyclical": {"Operating-margin stability (CV)"},
    "holding": {"Operating-margin stability (CV)", "Operating-margin direction", "FCF conversion (avg)"},
    "operating": set(),
    "young": {"EPS growth (CAGR)", "Revenue growth (CAGR)", "Operating-margin direction", "ROE (worst year)",
              "Share dilution (CAGR)", "Owner earnings positive every year"},
}


@dataclass
class BusinessType:
    type: str
    young: bool
    source: str                 # override / numbers / industry / default
    reason: str
    industry: str | None = None
    notes: list = field(default_factory=list)

    @property
    def method(self) -> str:
        return ("Growth the price implies only (fewer than 3 years of results); " if self.young else "") + METHOD[self.type]

    @property
    def label(self) -> str:
        return self.type + (" (young)" if self.young else "")


@lru_cache(maxsize=1)
def _cfg() -> tuple[dict, dict]:
    with open(PROJECT_ROOT / "config" / "industry_types.toml", "rb") as fh:
        ind = tomllib.load(fh)
    try:
        with open(PROJECT_ROOT / "config" / "type_overrides.toml", "rb") as fh:
            ov = tomllib.load(fh).get("overrides", {})
    except FileNotFoundError:
        ov = {}
    return ind, {k.upper(): v for k, v in ov.items()}


def _latest_fy_flow(sr):
    from ..nse.series import days
    for s, e in sr.durations():
        if 350 <= days(s, e) <= 380:
            return sr.flow(s, e), e
    return None, None


def _element(sr, el, start, end):
    obs = sr.dur.get((el, start, end))
    return sorted(obs)[-1][1] if obs else None


def classify(sr, annuals: list, industry: str | None = None) -> BusinessType:
    ind_cfg, overrides = _cfg()
    num = ind_cfg["numbers"]
    young = len(annuals) <= num["young_max_annuals"]
    if sr.symbol in overrides and overrides[sr.symbol] in TYPES:
        return BusinessType(overrides[sr.symbol], young, "override", "config/type_overrides.toml", industry)
    from ..nse.series import days
    fy = next(((s, e) for s, e in sr.durations() if 350 <= days(s, e) <= 380), None)
    d = sr.flow(*fy) if fy else (sr.flow(*sr.durations()[0]) if sr.durations() else {})
    rev = d.get("revenue")
    # lenders: the filing format says so (bank / NBFC formats), confirmed by where the revenue comes from
    if sr.fmt == "BANKING":
        return BusinessType("lender", young, "numbers", "files in the banking format", industry)
    span = fy or (sr.durations()[0] if sr.durations() else None)
    interest = _element(sr, "InterestEarned", *span) if span else None
    if sr.fmt == "NBFC" and rev and interest is not None:
        if interest > num["lender_interest_share"] * rev:
            return BusinessType("lender", young, "numbers", f"interest earned is {interest / rev:.0%} of revenue", industry)
    fin = d.get("interest_expense")
    if industry == "Financial Services" and rev and fin and fin > num["lender_finance_cost_share"] * rev:
        return BusinessType("lender", young, "numbers", f"finance cost is {fin / rev:.0%} of revenue", industry)
    if sr.fmt == "INSURANCE":       # before the holding test: an insurer's assets are mostly investments too
        return BusinessType("financial", young, "numbers", "files in the insurance format", industry)
    # holding company: mostly investments, little operating revenue
    inst = sr.instants()
    if inst:
        st = sr.stock(inst[0])
        a = st.get("total_assets")
        invest = sum(v for v in (sr.inst.get((el, inst[0])) for el in ("NoncurrentInvestments", "CurrentInvestments", "Investments"))
                     if v for v in [sorted(v)[-1][1]])
        if a and a > 0 and invest > num["holding_investment_share"] * a and (rev or 0) < num["holding_max_revenue_to_assets"] * a:
            return BusinessType("holding", young, "numbers", f"investments are {invest / a:.0%} of assets and revenue "
                                                             f"{(rev or 0) / a:.0%} of assets", industry)
    if sr.fmt == "NBFC":
        return BusinessType("financial", young, "numbers", "NBFC format, mostly fee income", industry)
    t = ind_cfg["industry"].get(industry or "")
    if t:
        return BusinessType(t, young, "industry", f"NSE industry: {industry}", industry)
    name = (sr.name or "").upper()
    hit = next((w for w in ind_cfg["name"]["cyclical"] if w in name), None)
    if hit:
        return BusinessType("cyclical", young, "numbers", f"commodity business (name: {hit.lower()})", industry)
    # margin swings mark a cycle only in a real-sized business with ordinary margins; a shell swinging between
    # -6,000% and -400% on tiny revenue is distressed, not cyclical (verified on the full list)
    margins = [a.operating_income / a.revenue for a in annuals if a.operating_income is not None and a.revenue and a.revenue > 0]
    sized = annuals and (annuals[0].revenue or 0) >= num["cyclical_min_revenue_cr"] * 1e7
    if (sized and len(margins) >= num["cyclical_min_years"] and all(-0.3 <= m <= 0.6 for m in margins)
            and statistics.pstdev(margins) > num["cyclical_margin_swing"]):
        return BusinessType("cyclical", young, "numbers", f"operating margin swings ({min(margins):.0%} to "
                                                          f"{max(margins):.0%} across years)", industry)
    return BusinessType("operating", young, "default", "operating business", industry)


def filter_checklist(qual: dict, bt: BusinessType) -> dict:
    """Drop the checks that do not apply to this business type and re-score (same shape as quality.buffett_checklist)."""
    skip = SKIP[bt.type] | (SKIP["young"] if bt.young else set())
    checks = [c for c in qual.get("checks", []) if c["name"] not in skip]
    judged = [c for c in checks if c["passed"] is not None]
    passed = sum(1 for c in judged if c["passed"])
    out = dict(qual)
    out.update(checks=checks, passed=passed, evaluated=len(judged), total=len(checks),
               score=passed / len(judged) if judged else None,
               coverage=len(judged) / len(checks) if checks else None,
               not_assessed=[c["name"] for c in checks if c["passed"] is None],
               critical_failures=[c["name"] for c in checks if c.get("critical")],
               skipped_for_type=sorted(skip & {c["name"] for c in qual.get("checks", [])}))
    return out
