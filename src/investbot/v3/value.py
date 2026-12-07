"""Principle 4: make growth cost money (value-driver formula, McKinsey "Valuation", Koller et al.).

    V = NOPAT1 x (1 - g / RONIC) / (r - g)

g / RONIC is the share of profit that must be reinvested to grow at g, so growth adds value only when the return
on new capital beats the discount rate. Two stages: growth starts at g and fades in a straight line to the
terminal rate by year 10; after year 10 returns on new capital fade halfway to the discount rate.

  operating / cyclical  value of operations + cash and liquid investments - debt - minority interest
  financial             the same formula on owners' profit and return on equity (client money and float are not
                        separable from the business, so there is no cash/debt bridge)
  lender                the same, on sustainable earnings = average ROE x book value; equivalent to the justified
                        price-to-book (ROE - g) / (r - g) in the steady state, and reported as such"""
from __future__ import annotations

from dataclasses import dataclass


def operating_value(nopat0: float, g0: float, roic: float, r: float, g_term: float = 0.05, years: int = 10,
                    fade: float = 0.5) -> float:
    """Present value of free cash flow: the design's two-stage value-driver model (unchanged)."""
    value, nopat = 0.0, nopat0
    for t in range(1, years + 1):
        g = g0 + (g_term - g0) * (t - 1) / (years - 1)          # straight-line fade
        nopat *= 1 + g
        fcf = nopat * (1 - g / roic)                            # reinvestment = g / ROIC
        value += fcf / (1 + r) ** t
    ronic = r + (roic - r) * fade                               # returns fade after year 10
    terminal = nopat * (1 + g_term) * (1 - g_term / ronic) / (r - g_term)
    return value + terminal / (1 + r) ** years


@dataclass
class Model:
    kind: str                    # operating / cyclical / financial / lender
    base: float                  # NOPAT (or owners' earnings) the model starts from
    base_note: str
    returns: float               # ROIC (or ROE) used for reinvestment
    returns_note: str
    r: float
    g_term: float
    fade: float
    years: int
    cash: float = 0.0
    debt: float = 0.0
    minority: float = 0.0
    shares: float = 1.0
    book_per_share: float | None = None

    def per_share(self, g: float) -> float:
        v = operating_value(self.base, g, self.returns, self.r, self.g_term, self.years, self.fade)
        if self.kind in ("operating", "cyclical"):
            v += self.cash - self.debt - self.minority
        return v / self.shares

    def bridge(self) -> list[tuple[str, float]]:
        if self.kind not in ("operating", "cyclical"):
            return []
        return [("+ cash and liquid investments", self.cash), ("- debt", -self.debt), ("- minority interest", -self.minority)]


def build_model(bt, x, cfg: dict, r: float) -> tuple[Model | None, str | None]:
    """(model, None) or (None, reason the company cannot be valued)."""
    v = cfg["value"]
    if not x.shares or x.shares <= 0:
        return None, "share count not filed"
    common = dict(r=r, g_term=v["terminal_growth"], fade=v["fade"], years=v["years"], shares=x.shares)
    lo, hi = v["returns_floor"], v["returns_cap"]
    if bt.type == "lender":
        if not x.equity or x.equity <= 0 or x.roe is None:
            return None, "no positive book value or return on equity"
        roe = min(max(x.roe, lo), hi)
        base = roe * x.equity
        return Model("lender", base, f"sustainable earnings = average ROE {x.roe:.1%} x book value Rs {x.equity / 1e7:,.0f} cr",
                     roe, f"average return on equity {x.roe:.1%} ({len(x.roe_years)} year(s))",
                     book_per_share=x.equity / x.shares, **common), None
    if bt.type == "financial":
        if x.ni_ttm is None or x.ni_ttm <= 0:
            return None, "no positive trailing earnings"
        if x.roe is None or x.roe <= 0:
            return None, "no positive return on equity"
        roe = min(max(x.roe, lo), hi)
        return Model("financial", x.ni_ttm, f"owners' profit, {x.ttm_note}", roe,
                     f"average return on equity {x.roe:.1%}", book_per_share=(x.equity or 0) / x.shares, **common), None
    if bt.type == "holding":
        return None, "holding company: needs the market value of its holdings (not available offline)"
    # operating and cyclical: NOPAT
    if bt.type == "cyclical" and x.op_margins and x.revenue_ttm:
        n = min(len(x.op_margins), v["cyclical_years"])
        m = sum(x.op_margins[:n]) / n
        base = m * x.revenue_ttm * (1 - x.tax_rate)
        note = (f"normalised: average operating margin {m:.1%} over {n} year(s) x trailing revenue "
                f"Rs {x.revenue_ttm / 1e7:,.0f} cr x (1 - {x.tax_rate:.0%} tax)")
    else:
        base, note = x.nopat, x.nopat_note + f"; {x.ttm_note}"
    if base is None or base <= 0:
        return None, "no positive operating profit after tax to value"
    if x.roic is None:
        roic, rnote = hi, f"invested capital is nil or negative (cash exceeds capital): return capped at {hi:.0%}"
    else:
        roic = min(max(x.roic, lo), hi)
        rnote = f"average ROIC {x.roic:.1%} ({len(x.roic_years)} year(s))" + (f", capped at {hi:.0%}" if x.roic > hi else "") \
            + (f", floored at {lo:.0%}" if x.roic < lo else "")
    return Model(bt.type, base, note, roic, rnote, cash=x.cash, debt=x.debt, minority=x.minority,
                 book_per_share=(x.equity or 0) / x.shares, **common), None


def reinvestment_cap(model: Model, x, cfg: dict) -> tuple[float | None, str]:
    """Growth the company can fund: reinvestment rate x return on capital (Principle 4 consistency check).
    A company paying out more than it earns (Accelya) cannot fund growth above what needs no new capital."""
    unfunded = cfg["value"]["max_unfunded_growth"]
    if model.kind in ("operating", "cyclical"):
        if x.reinvestment_rate is None:
            return None, ""
        fundable = x.reinvestment_rate * model.returns
        cap = max(fundable, unfunded)
        return cap, (f"reinvests {x.reinvestment_rate:.0%} of operating profit at {model.returns:.0%} return: funds about "
                     f"{fundable:.0%} growth; growth above {cap:.0%} is not used")
    if x.payout is None:
        return None, ""
    fundable = (1 - x.payout) * model.returns
    cap = max(fundable, unfunded)
    return cap, (f"retains {1 - x.payout:.0%} of profit at {model.returns:.0%} return on equity: funds about {fundable:.0%} "
                 f"growth; growth above {cap:.0%} is not used")


def steady_state_value(nopat1: float, g: float, ronic: float, r: float) -> float:
    """V = NOPAT1 x (1 - g / RONIC) / (r - g): the one-stage value-driver formula (design's worked example)."""
    return nopat1 * (1 - g / ronic) / (r - g)


def justified_pb(roe: float, g: float, r: float) -> float:
    """P/B = (ROE - g) / (r - g): the steady-state lender case of the same formula."""
    return (roe - g) / (r - g)
