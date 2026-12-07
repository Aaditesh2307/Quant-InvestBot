"""Reported-fact ratios. Everything here is arithmetic on statements; no judgement."""
from __future__ import annotations

from ..models import AnnualFinancials, CompanyFundamentals
from .util import avg, cagr, clamp, cv, div


def year_metrics(cur: AnnualFinancials, prev: AnnualFinancials | None) -> dict:
    # Returns use average equity/capital when the prior year is available (less distortion from big years).
    eq = cur.common_equity
    eq_avg = (eq + prev.common_equity) / 2 if (prev and eq is not None and prev.common_equity is not None) else eq
    # Missing debt must stay missing: treating it as 0 made unknown-debt companies look debt-free.
    cap = eq + cur.total_debt if (eq is not None and cur.total_debt is not None) else None
    ebit = cur.ebit if cur.ebit is not None else cur.operating_income
    fcf = (cur.operating_cash_flow - cur.capex) if (cur.operating_cash_flow is not None and cur.capex is not None) else None
    return {
        "period_end": cur.period_end.isoformat(),
        "revenue": cur.revenue,
        "net_income": cur.net_income,
        "eps": div(cur.net_income, cur.shares_outstanding),
        "bvps": div(cur.common_equity, cur.shares_outstanding),
        "operating_margin": div(cur.operating_income, cur.revenue),
        "net_margin": div(cur.net_income, cur.revenue),
        "gross_margin": div(cur.gross_profit, cur.revenue),
        "roe": div(cur.net_income, eq_avg) if (eq_avg or 0) > 0 else None,
        "roce": div(ebit, cap) if (cap or 0) > 0 else None,
        "roa": div(cur.net_income, cur.total_assets),
        "debt_to_equity": div(cur.total_debt, eq) if (eq or 0) > 0 else None,
        "interest_coverage": div(ebit, cur.interest_expense) if cur.interest_expense else None,
        # Explicit zero interest (reported) is different from interest not reported (None).
        "no_interest": cur.interest_expense == 0,
        "current_ratio": div(cur.current_assets, cur.current_liabilities),
        "asset_turnover": div(cur.revenue, cur.total_assets),
        "fcf": fcf,
        "fcf_conversion": div(fcf, cur.net_income) if (cur.net_income or 0) > 0 else None,
        "payout_ratio": clamp(div(cur.dividends_paid, cur.net_income), 0, 1.5)
        if (cur.net_income or 0) > 0 and cur.dividends_paid is not None else None,
        "shares": cur.shares_outstanding,
        "cash": cur.cash_and_investments,
        "equity": cur.common_equity,
        "dividends": cur.dividends_paid,
        "dps": div(cur.dividends_paid, cur.shares_outstanding),
    }


def history(f: CompanyFundamentals) -> list[dict]:
    a = f.annuals
    return [year_metrics(a[i], a[i + 1] if i + 1 < len(a) else None) for i in range(len(a))]


def balance_sheet_per_share(latest: AnnualFinancials) -> dict:
    """The brief's formula, made correct. (Assets - Liabilities) / shares includes minority holders'
    share of subsidiaries and preference capital, which do not belong to common shareholders."""
    sh = latest.shares_outstanding
    raw = (latest.total_assets - latest.total_liabilities) if (
        latest.total_assets is not None and latest.total_liabilities is not None) else None
    adj = None if raw is None else raw - (latest.minority_interest or 0) - (latest.preferred_equity or 0)
    tangible = None
    if latest.common_equity is not None:
        tangible = latest.common_equity - (latest.goodwill_intangibles or 0)
    ncav = None
    if latest.current_assets is not None and latest.total_liabilities is not None:
        ncav = latest.current_assets - latest.total_liabilities - (latest.preferred_equity or 0)
    return {
        "net_assets_raw": raw,
        "bvps_raw_formula": div(raw, sh),        # (TA - TL) / shares, exactly as in the brief
        "bvps": div(adj, sh),                     # minus minority interest and preference capital
        "tangible_bvps": div(tangible, sh),
        # what a shareholder owns after options / convertibles are exercised: the conservative book value
        "tangible_bvps_diluted": div(tangible, max(sh or 0, latest.diluted_shares or 0) or None),
        "bvps_diluted": div(adj, max(sh or 0, latest.diluted_shares or 0) or None),
        "ncav_per_share": div(ncav, sh),          # Graham net-net: current assets - ALL liabilities
    }


def growth_profile(hist: list[dict]) -> dict:
    """hist newest first."""
    n = len(hist) - 1
    newest, oldest = (hist[0], hist[-1]) if hist else ({}, {})
    roe3 = avg(h["roe"] for h in hist[:3])
    payout3 = avg(h["payout_ratio"] for h in hist[:3])
    sustainable = roe3 * (1 - min(payout3, 1.0)) if (roe3 is not None and payout3 is not None) else None
    return {
        "years": n,
        "revenue_cagr": cagr(newest.get("revenue"), oldest.get("revenue"), n),
        "eps_cagr": cagr(newest.get("eps"), oldest.get("eps"), n),
        "bvps_cagr": cagr(newest.get("bvps"), oldest.get("bvps"), n),
        "share_count_cagr": cagr(newest.get("shares"), oldest.get("shares"), n),
        "sustainable_growth": sustainable,       # ROE x retention ratio
        "roe_avg": avg(h["roe"] for h in hist),
        "roe_min": min((h["roe"] for h in hist if h["roe"] is not None), default=None),
        "roce_avg": avg(h["roce"] for h in hist),
        "operating_margin_avg": avg(h["operating_margin"] for h in hist),
        "operating_margin_cv": cv(h["operating_margin"] for h in hist),
        "fcf_conversion_avg": avg(h["fcf_conversion"] for h in hist),
        "payout_avg": payout3,
        "operating_margin_slope": slope([h["operating_margin"] for h in reversed(hist)]),   # per year, oldest first
        "margin_first_last": ((hist[-1].get("operating_margin"), hist[0].get("operating_margin")) if hist else (None, None)),
    }


def slope(ys: list) -> float | None:
    """Least-squares slope per step (None when fewer than 3 points)."""
    pts = [(i, y) for i, y in enumerate(ys) if y is not None]
    if len(pts) < 3:
        return None
    n = len(pts)
    mx, my = sum(x for x, _ in pts) / n, sum(y for _, y in pts) / n
    den = sum((x - mx) ** 2 for x, _ in pts)
    return sum((x - mx) * (y - my) for x, y in pts) / den if den else None


def dividend_health(hist: list[dict]) -> dict:
    """Is the dividend paid out of earnings, or out of the balance sheet? (review: Accelya paid Rs 127 cr on
    Rs 95 cr profit, cash Rs 169 -> 76 cr, equity Rs 288 -> 250 cr, final dividend cut Rs 40 -> 35)."""
    if not hist or not any(h.get("dividends") for h in hist):
        return {"pays": False, "flags": [], "ok": None}
    h0, hn = hist[0], hist[-1]
    flags = []
    payout = h0.get("payout_ratio")
    if payout is not None and payout > 1.0:
        flags.append(f"dividends {payout:.0%} of profit")
    if (h0.get("net_income") or 0) <= 0 and h0.get("dividends"):
        flags.append("dividend paid in a loss year")
    if h0.get("cash") is not None and hn.get("cash") and h0["cash"] < 0.8 * hn["cash"]:
        flags.append(f"cash fell {1 - h0['cash'] / hn['cash']:.0%}")
    if h0.get("equity") is not None and hn.get("equity") and h0["equity"] < 0.95 * hn["equity"]:
        flags.append(f"equity fell {1 - h0['equity'] / hn['equity']:.0%}")
    if len(hist) >= 2 and hist[0].get("dps") and hist[1].get("dps") and hist[0]["dps"] < 0.95 * hist[1]["dps"]:
        flags.append(f"dividend per share cut {1 - hist[0]['dps'] / hist[1]['dps']:.0%}")
    # Unsustainable = paying more than it earns AND the balance sheet is shrinking to fund it
    funded_by_bs = any(f.startswith(("dividends", "dividend paid")) for f in flags) and \
        any(f.startswith(("cash fell", "equity fell")) for f in flags)
    return {"pays": True, "flags": flags, "ok": not funded_by_bs}


def market_multiples(price: float, latest_hist: dict, per_share: dict, normalized_oe_ps: float | None) -> dict:
    eps, bvps = latest_hist.get("eps"), per_share.get("bvps")
    return {
        "pe": div(price, eps) if (eps or 0) > 0 else None,
        "pb": div(price, bvps) if (bvps or 0) > 0 else None,
        "earnings_yield": div(eps, price),
        "owner_earnings_yield": div(normalized_oe_ps, price),
        "fcf_yield": div(div(latest_hist.get("fcf"), latest_hist.get("shares")), price),
    }
