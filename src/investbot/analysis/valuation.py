"""Intrinsic value models.

Primary (non-financials): two-stage owner-earnings DCF on an EQUITY basis. Owner earnings are after
interest, so they are discounted at the cost of equity and no net-debt bridge is applied (mixing the
two is the classic double count). Stage 1 grows at g for `high_growth_years`, stage 2 fades linearly
to terminal growth, then a Gordon terminal value.

Primary (banks/NBFCs/insurers): justified price-to-book = (ROE - g) / (r - g). Owner earnings and
capex mean nothing for a lender.

Cross-checks (never the headline): earnings-power value (zero growth), Graham number, book value,
and a reverse DCF that tells you what growth the current price already assumes."""
from __future__ import annotations

import math

from .util import clamp


def dcf_value(oe0: float, r: float, g: float, g_term: float, high_years: int = 5, fade_years: int = 5) -> dict:
    """Total equity value from current owner earnings oe0 (absolute or per share)."""
    if r <= g_term:
        raise ValueError("discount rate must exceed terminal growth")
    n = high_years + fade_years
    oe, pv_explicit, flows = oe0, 0.0, []
    for t in range(1, n + 1):
        gt = g if t <= high_years else g + (g_term - g) * (t - high_years) / fade_years
        oe *= 1 + gt
        pv = oe / (1 + r) ** t
        pv_explicit += pv
        flows.append({"year": t, "growth": gt, "owner_earnings": oe, "pv": pv})
    tv = oe * (1 + g_term) / (r - g_term)
    pv_tv = tv / (1 + r) ** n
    total = pv_explicit + pv_tv
    return {"value": total, "pv_explicit": pv_explicit, "pv_terminal": pv_tv,
            "terminal_share": pv_tv / total if total else None, "flows": flows}


def reverse_dcf(price_per_share: float, oe0_ps: float, r: float, g_term: float,
                high_years: int = 5, fade_years: int = 5) -> float | None:
    """Stage-1 growth that makes DCF value == price. None if outside [-30%, 60%] or OE <= 0."""
    if oe0_ps is None or oe0_ps <= 0 or price_per_share <= 0:
        return None
    f = lambda g: dcf_value(oe0_ps, r, g, g_term, high_years, fade_years)["value"] - price_per_share
    lo, hi = -0.30, 0.60
    if f(lo) > 0 or f(hi) < 0:
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


CYCLICAL_SECTORS = {"energy", "basic materials", "utilities"}


def risk_profile(hist: list[dict], growth: dict, v: dict, sector: str | None = None) -> dict:
    """Cost of equity and forecast horizon from the company's own record (no market beta needed).
    quality: ROE >= quality_min_roe every year, D/E <= 0.5, no loss year  -> lower rate
    risky:   D/E > 1, any loss year, or interest cover < 3x               -> higher rate
    moat:    quality + ROE >= moat_min_roe every year + stable margins  -> longer high-return period"""
    t = v.get("risk_tiers") or {}
    base = {"tier": "default", "discount_rate": t.get("default_rate", v["discount_rate"]),
            "high_growth_years": v["high_growth_years"], "fade_years": v["fade_years"], "moat": False, "why": []}
    if not t or not hist:
        return base
    roes = [h["roe"] for h in hist if h.get("roe") is not None]
    des = [h["debt_to_equity"] for h in hist[:1] if h.get("debt_to_equity") is not None]
    loss = any((h.get("net_income") or 0) < 0 for h in hist)
    cover = hist[0].get("interest_coverage")
    de = des[0] if des else None
    why = []
    if loss or (de is not None and de > t["risky_max_debt_to_equity"]) or (
            cover is not None and not hist[0].get("no_interest") and cover < t["risky_min_interest_coverage"]):
        why = [x for x, c in (("a loss year in the record", loss),
                               (f"debt/equity {de:.2f}" if de is not None else "", de is not None and de > t["risky_max_debt_to_equity"]),
                               (f"interest cover {cover:.1f}x" if cover is not None else "", cover is not None and cover < t["risky_min_interest_coverage"]))
               if c]
        return {**base, "tier": "risky", "discount_rate": t["risky_rate"], "why": why}
    if (sector or "").strip().lower() in CYCLICAL_SECTORS:
        # Commodity / regulated-utility earnings swing with prices: a high ROE at a cycle peak is not a franchise.
        # Default rate, normal horizon, no growth floor (verified need: Coal India FY26 at 11% + growth floor
        # valued at ~19x peak earnings vs a market multiple of ~7x).
        return {**base, "why": [f"{sector}: cyclical earnings, default discount rate, no quality-tier floor"]}
    if len(roes) >= 3 and min(roes) >= t["quality_min_roe"] and (de is None or de <= 0.5):
        prof = {**base, "tier": "quality", "discount_rate": t["quality_rate"],
                "why": [f"ROE >= {t['quality_min_roe']:.0%} every year (min {min(roes):.0%})", "low debt", "no loss years"]}
        cvm = growth.get("operating_margin_cv")
        cyclical = (sector or "").strip().lower() in CYCLICAL_SECTORS
        if cyclical:
            prof["why"].append(f"{sector}: commodity/cyclical earnings, so no extended high-return horizon "
                               "(a few strong years at a cycle peak are not a durable advantage)")
        if not cyclical and min(roes) >= t["moat_min_roe"] and (cvm is None or cvm <= 0.25):
            prof.update(moat=True, high_growth_years=t["moat_high_growth_years"], fade_years=t["moat_fade_years"])
            prof["why"].append(f"ROE >= {t['moat_min_roe']:.0%} every year with stable margins: durable advantage, "
                               f"{t['moat_high_growth_years']}+{t['moat_fade_years']}-year horizon")
        return prof
    return base


def base_growth(growth: dict, v: dict, tier: str = "default") -> tuple[float, list[str]]:
    """The LOWER of revenue and EPS growth over the record, capped (model 2.1, after the Accelya review).
    v2.0 took the median of revenue, EPS and sustainable growth and then floored quality companies at the 6%
    terminal rate: Accelya (EPS -9%/yr, revenue +4.3%/yr) was valued at 6% growth forever -> Rs 1,901 vs a
    price of Rs 947 that implies -1.2%. Rules:
      * EPS shrinking: 0-2% (revenue growth, capped at 2%, never below 0): no recovery is assumed;
      * otherwise the lower of the two (a company cannot grow owner earnings faster than both for long);
      * quality-tier floor to the terminal rate only when BOTH grew at least that fast's half (a real compounder
        in a soft patch), never when the record shows decline."""
    notes = []
    rev, eps = growth.get("revenue_cagr"), growth.get("eps_cagr")
    yrs = growth.get("years", "?")
    if rev is None and eps is None:
        g = v["terminal_growth"] / 2
        notes.append(f"No usable growth history; base growth set to {g:.1%} (half the terminal rate)")
    elif eps is not None and eps < 0:
        g = min(max(rev or 0.0, 0.0), 0.02)
        notes.append(f"EPS shrank {eps:.1%}/yr over {yrs} years: base growth {g:.1%} (revenue growth"
                     f"{f' {rev:.1%}' if rev is not None else ' n/a'}, capped at 2%); no recovery assumed")
    else:
        cands = [x for x in (rev, eps) if x is not None]
        g = min(cands)
        notes.append("Base growth = lower of " + ", ".join(f"{k} {x:.1%}" for k, x in (("revenue CAGR", rev), ("EPS CAGR", eps))
                                                       if x is not None) + f" = {g:.1%} (history: {yrs} years)")
        t = v.get("risk_tiers") or {}
        half = v["terminal_growth"] / 2
        if (tier == "quality" and t.get("quality_growth_floor_to_terminal") and g < v["terminal_growth"]
                and all(x is not None and x >= half for x in (rev, eps))):
            notes.append(f"Quality-tier floor: raised from {g:.1%} to terminal growth {v['terminal_growth']:.0%} "
                         f"(both revenue and EPS grew >= {half:.0%}/yr)")
            g = v["terminal_growth"]
    g_c = clamp(g, v["growth_floor"], v["growth_cap"])
    if g_c != g:
        notes.append(f"Clamped to {g_c:.1%} (bounds {v['growth_floor']:.0%}..{v['growth_cap']:.0%})")
    return g_c, notes


def growth_ladder(oe0_ps: float, v: dict, rates=(0.0, 0.02, 0.04, 0.06)) -> dict:
    """Fair value per share at fixed growth rates (stage 1), same discount rate and horizon: shows how much of
    the value is the growth assumption."""
    out = {}
    gt = v["terminal_growth"]
    for g in rates:
        r = v["discount_rate"]
        out[f"{g:.2f}"] = dcf_value(oe0_ps, r, g, min(gt, max(g, 0.0)) if g < gt else gt,
                                    v["high_growth_years"], v["fade_years"])["value"] if r > gt + 0.01 else None
    return out


def owner_earnings_scenarios(oe: dict, shares: float, growth: dict, v: dict, tier: str = "default") -> dict:
    base_oe = oe.get("valuation_base", oe["normalized"])
    if not shares or base_oe is None:
        return {"available": False, "reason": "owner earnings could not be estimated (too many missing years) or share count missing"}
    if base_oe <= 0:
        return {"available": False, "reason": "owner earnings (before working-capital swings) are negative; DCF not meaningful"}
    g, notes = base_growth(growth, v, tier)
    notes.append("Cash-flow base = owner earnings before working-capital swings (net income − one-offs + D&A − "
                 "maintenance capex − lease payments): average owner-earnings margin over the last years × latest "
                 "revenue" + (f" ({oe['oe_margin_avg']:.1%} margin)" if oe.get("oe_margin_avg") is not None else "")
                 + "; WC build-up is treated as growth investment")
    r, gt = v["discount_rate"], v["terminal_growth"]
    if g < gt:
        # A company growing slower than the terminal rate is not assumed to speed up later: terminal = base growth
        # (v2.0 faded every company up to 6% forever, which put growth back into a "0% growth" valuation).
        notes.append(f"Terminal growth lowered from {gt:.0%} to the base growth {max(g, 0.0):.1%}: no later speed-up assumed")
        gt = max(g, 0.0)
    hy, fy = v["high_growth_years"], v["fade_years"]
    norm_ps = base_oe / shares
    lat = oe.get("latest_ex_wc", oe["latest"])
    latest_ps = max(lat, 0) / shares if lat is not None else norm_ps
    cases = {
        "bear": dict(oe0=min(norm_ps, latest_ps) or norm_ps * 0.8, g=g * v["bear_growth_multiplier"] if g > 0 else g - 0.02,
                     r=r + v["bear_discount_rate_delta"], g_term=max(gt - 0.01, 0.0)),
        "base": dict(oe0=norm_ps, g=g, r=r, g_term=gt),
        "bull": dict(oe0=max(norm_ps, latest_ps), g=min(g + v["bull_growth_add"], v["growth_cap"] + v["bull_growth_add"]),
                     r=r + v["bull_discount_rate_delta"], g_term=gt),
    }
    out = {}
    for name, c in cases.items():
        if c["r"] <= c["g_term"] + 0.01:
            c["r"] = c["g_term"] + 0.02
        res = dcf_value(c["oe0"], c["r"], c["g"], c["g_term"], hy, fy)
        out[name] = {**c, "value": res["value"], "terminal_share": res["terminal_share"], "flows": res["flows"]}
    # sensitivity grid for base case: discount rate x growth
    grid = []
    for dr in (-0.02, -0.01, 0.0, 0.01, 0.02):
        row = {"r": r + dr, "values": {}}
        for dg in (-0.04, -0.02, 0.0, 0.02, 0.04):
            gg = g + dg
            row["values"][f"{gg:.3f}"] = (dcf_value(norm_ps, r + dr, gg, gt, hy, fy)["value"]
                                          if r + dr > gt + 0.01 else None)
        grid.append(row)
    if out["base"]["value"] <= 0:
        return {"available": False, "reason": "base-case value is not positive"}
    ladder = growth_ladder(norm_ps, v)
    g_cons = g / 2 if g > 0 else g      # conservative: half the base growth, held forever
    conservative = dcf_value(norm_ps, r, g_cons, min(gt, max(g_cons, 0.0)), hy, fy)["value"]
    return {"available": True, "method": "owner_earnings_dcf", "base_growth": g, "notes": notes,
            "normalized_oe_per_share": norm_ps, "latest_oe_per_share": latest_ps,
            "cases": out, "sensitivity": grid, "growth_ladder": ladder,
            "conservative": {"growth": g_cons, "value": conservative}}


def provisional_scenarios(oe: dict, shares: float, v: dict) -> dict:
    """1-2 years of history: no growth rate can be measured, so value only what exists today.
    bear = no-growth value at r+1% on the weaker year, base = earnings-power value (OE / r),
    bull = steady growth at the terminal rate forever (Gordon)."""
    ng = oe.get("normalized_no_growth")
    if not shares or ng is None:
        return {"available": False, "reason": "owner earnings could not be estimated or share count missing"}
    if ng <= 0:
        return {"available": False, "reason": "owner earnings are negative; no earnings-power value"}
    r, gt = v["discount_rate"], v["terminal_growth"]
    norm = ng / shares                     # zero-growth owner earnings: no growth capex, no working-capital build
    low = norm
    rb = r + v["bear_discount_rate_delta"]
    cases = {
        "bear": {"oe0": low, "g": 0.0, "r": rb, "g_term": 0.0, "value": low / rb, "terminal_share": None},
        "base": {"oe0": norm, "g": 0.0, "r": r, "g_term": 0.0, "value": norm / r, "terminal_share": None},
        "bull": {"oe0": norm, "g": gt, "r": r, "g_term": gt, "value": norm * (1 + gt) / (r - gt), "terminal_share": None},
    }
    return {"available": True, "method": "earnings_power_provisional", "base_growth": 0.0,
            "normalized_oe_per_share": norm, "latest_oe_per_share": low, "cases": cases, "sensitivity": [],
            "notes": ["PROVISIONAL: too little history to measure growth. Fair value = earnings-power value "
                      "(no-growth owner earnings ÷ discount rate: maintenance capex = D&A, working-capital build "
                      f"excluded as growth investment); bull case = steady growth at {gt:.0%} forever. "
                      "Zero growth can show a stock is cheap, not that it is too expensive: see the reverse DCF."]}


def justified_pb_scenarios(bvps: float | None, growth: dict, v: dict) -> dict:
    roe = growth.get("roe_avg")
    if not bvps or bvps <= 0 or roe is None:
        return {"available": False, "reason": "book value or ROE missing"}
    r, gt = v["discount_rate"], v["terminal_growth"]
    sg = growth.get("sustainable_growth")
    sg = gt if sg is None else min(sg, v["growth_cap"])
    g = gt + 0.5 * (sg - gt)
    notes = [f"ROE (avg) {roe:.1%}; growth = midpoint of terminal {gt:.1%} and sustainable {sg:.1%} = {g:.1%}",
             "Simplified bank/NBFC model: asset quality (GNPA/NNPA), capital adequacy and CASA are NOT checked."]
    cases = {}
    for name, (droe, dr) in {"bear": (-0.02, v["bear_discount_rate_delta"]), "base": (0.0, 0.0),
                             "bull": (0.01, v["bull_discount_rate_delta"])}.items():
        rr = r + dr
        gg = min(g, rr - 0.03)
        pb = max((roe + droe - gg) / (rr - gg), 0.0)
        cases[name] = {"roe": roe + droe, "r": rr, "g": gg, "justified_pb": pb, "value": pb * bvps}
    if cases["base"]["value"] <= 0:
        # ROE <= growth: each rupee retained earns less than shareholders require. Not a crash, a finding.
        return {"available": False, "value_destroying": True,
                "reason": f"ROE {roe:.1%} does not exceed growth {g:.1%}: justified P/B is zero, "
                          "the business earns below its cost of equity"}
    return {"available": True, "method": "justified_pb", "base_growth": g, "notes": notes, "cases": cases,
            "sensitivity": []}


def cross_checks(eps: float | None, bvps: float | None, norm_oe_ps: float | None, r: float) -> dict:
    graham = math.sqrt(22.5 * eps * bvps) if (eps and bvps and eps > 0 and bvps > 0) else None
    epv = norm_oe_ps / r if (norm_oe_ps and norm_oe_ps > 0) else None
    return {"graham_number": graham, "earnings_power_value": epv, "book_value": bvps}
