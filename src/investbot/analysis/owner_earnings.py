"""Buffett (1986 letter) owner earnings:
    OE = net income - one-off items + D&A (+ other non-cash) - maintenance capex - working capital needed

Maintenance capex is not reported, so it is estimated with Bruce Greenwald's method:
    growth capex     = (average net PP&E / revenue) x revenue increase
    maintenance capex = total capex - growth capex
then bounded conservatively: never below D&A (Indian D&A is at historical cost, so it tends to understate
replacement cost) unless total capex itself is lower, and never above total capex.

Why NI + D&A + dWC instead of OCF - capex: under Ind AS, interest/dividend received is usually classified
as investing cash flow, so OCF understates owner cash for cash-rich companies."""
from __future__ import annotations

from ..models import CompanyFundamentals
from .util import avg, div


def compute(f: CompanyFundamentals, normalize_years: int = 3) -> dict:
    a = f.annuals  # newest first
    ratios = [div(x.net_ppe, x.revenue) for x in a if x.net_ppe is not None and (x.revenue or 0) > 0]
    ppe_to_sales = avg(ratios)
    rows, warnings = [], []
    for i, cur in enumerate(a):
        prev = a[i + 1] if i + 1 < len(a) else None
        if cur.net_income is None:
            continue
        imputed: list[str] = []
        capex, dep, dwc = cur.capex, cur.depreciation, cur.change_in_working_capital
        d_rev = (cur.revenue - prev.revenue) if (prev and cur.revenue is not None and prev.revenue is not None) else None
        if capex is None and dep is None:
            # Nothing to estimate reinvestment from. Using 0 would make OE = net income + dWC, i.e. overstate it.
            rows.append({"period_end": cur.period_end.isoformat(), "net_income": cur.net_income,
                         "unusual_items": cur.unusual_items or 0.0, "depreciation": None, "change_in_wc": dwc,
                         "total_capex": None, "maintenance_capex": None, "method": "not estimable: capex and D&A missing",
                         "owner_earnings": None, "shares": cur.shares_outstanding, "oe_per_share": None,
                         "imputed": ["capex", "D&A"]})
            warnings.append(f"{cur.period_end}: capex and D&A both missing, owner earnings not estimated for this year")
            continue
        if dep is None:
            dep = 0.0
            imputed.append("D&A")
        if capex is None:
            maint = dep
            method = "capex missing: maintenance = D&A"
            imputed.append("capex")
        else:
            if d_rev is not None:
                growth_capex = (ppe_to_sales or 0) * max(d_rev, 0.0)
                maint = min(capex, max(capex - growth_capex, dep))
                method = "greenwald"
                # A plant built ahead of revenue (flat sales, big capex) is growth spending, not upkeep: Greenwald
                # alone books it all as maintenance (verified Acutaas FY24: capex Rs 280 cr, D&A Rs 16 cr ->
                # owner earnings -Rs 156 cr). Replacement cost is capped at 2x D&A (D&A is at historical cost).
                if dep and maint > 2 * dep:
                    maint = 2 * dep
                    method = "greenwald, capped at 2x D&A (rest treated as growth capex)"
            else:
                # No prior-year revenue, so growth capex cannot be separated. Treating ALL capex as maintenance
                # wildly understates expanding companies (Schaeffler FY2024: capex 2.6x D&A -> OE 1/6 of profit).
                maint = min(capex, dep)
                method = "no prior year: maintenance = D&A (standard proxy)"
                imputed.append("maintenance capex (no prior year)")
        if dwc is None:
            dwc = 0.0
            imputed.append("working-capital change")
        if imputed:
            warnings.append(f"{cur.period_end}: {', '.join(imputed)} missing, estimated (see method)")
        unusual = cur.unusual_items or 0.0  # no one-off data = assume none (cannot be inferred)
        if cur.net_income and abs(unusual) > 0.10 * abs(cur.net_income):
            warnings.append(f"{cur.period_end}: one-off items of {unusual / 1e7:,.0f} cr "
                            f"({unusual / cur.net_income:+.0%} of net income) excluded from owner earnings")
        lease = cur.lease_payments or 0.0
        if lease and cur.net_income and lease > 0.05 * abs(cur.net_income):
            warnings.append(f"{cur.period_end}: lease payments of {lease / 1e7:,.0f} cr deducted (their depreciation "
                            "is added back with D&A, so the cash cost must come off)")
        oe = cur.net_income - unusual + dep + dwc - maint - lease
        rows.append({
            "period_end": cur.period_end.isoformat(), "net_income": cur.net_income, "unusual_items": unusual,
            "depreciation": dep, "change_in_wc": dwc, "total_capex": capex, "maintenance_capex": maint,
            "method": method, "lease_payments": lease, "owner_earnings": oe, "shares": cur.shares_outstanding,
            "oe_per_share": div(oe, cur.shares_outstanding), "imputed": imputed,
            "oe_ex_wc": oe - dwc,   # no-growth view: working-capital build-up is growth investment
            "revenue": cur.revenue,
        })
    window = rows[:normalize_years]
    valid = [r["owner_earnings"] for r in window if r["owner_earnings"] is not None]
    # Need at least 2 real years in the window (or the only year available) to call it "normalized".
    normalized = avg(valid) if len(valid) >= min(2, len(window)) and valid else None
    latest = rows[0]["owner_earnings"] if rows else None
    epv_valid = [r["oe_ex_wc"] for r in window if r.get("oe_ex_wc") is not None]
    # Valuation base excludes working-capital swings: Buffett deducts only the capital needed to keep unit
    # volume, and year-to-year WC moves are mostly growth investment or timing (verified: Titan FY25 gold
    # inventory build turned Rs 3,337 cr profit into -1,806 cr OE; ACC FY26 Rs 2,137 cr -> -2,583 cr).
    base_valid = epv_valid
    valuation_base = avg(base_valid) if len(base_valid) >= min(2, len(window)) and base_valid else None
    # Normalise the MARGIN, not the level (model 2.1): averaging rupee amounts over 3 years understates a growing
    # company at today's size (verified: Acutaas OE Rs 216 / 123 / -156 cr -> average Rs 61 cr; Shilpa Medicare
    # Rs 213 / 96 / 28 cr -> Rs 112 cr). Average owner-earnings margin x latest revenue keeps the smoothing of
    # good and bad years without pricing the company at its size three years ago.
    margins = [r["oe_ex_wc"] / r["revenue"] for r in window
               if r.get("oe_ex_wc") is not None and r.get("revenue") and r["revenue"] > 0]
    rev0 = rows[0].get("revenue") if rows else None
    level_base = valuation_base
    if len(margins) >= min(2, len(window)) and margins and rev0 and rev0 > 0:
        valuation_base = avg(margins) * rev0
    latest_ex_wc = rows[0].get("oe_ex_wc") if rows else None
    # A missing WC line no longer affects the valuation base, so it does not lower confidence.
    imputed_in_window = [f"FY{r['period_end'][:4]}: {', '.join(x for x in r['imputed'] if x != 'working-capital change')}"
                         for r in window if [x for x in r["imputed"] if x != "working-capital change"]]
    return {
        "rows": rows,
        "ppe_to_sales": ppe_to_sales,
        "latest": latest,
        "normalized": normalized,
        "normalize_years": len(valid),
        # None = could not tell (a year was not estimable); False = a real year was <= 0
        "all_positive": (None if any(r["owner_earnings"] is None for r in rows)
                         else bool(rows) and all(r["owner_earnings"] > 0 for r in rows)),
        "oe_to_net_income": div(normalized, avg(r["net_income"] for r in window)),
        "imputed_in_window": imputed_in_window,
        "normalized_no_growth": avg(epv_valid) if epv_valid else None,
        "valuation_base": valuation_base,
        "valuation_base_level_avg": level_base,
        "oe_margin_avg": avg(margins) if margins else None,
        "latest_ex_wc": latest_ex_wc,
        "warnings": warnings,
    }
