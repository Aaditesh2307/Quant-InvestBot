"""Turns valuation + quality into a decision. Rules are explicit and every reason is recorded.

  BUY        quality passes AND price <= buy-below (base value x (1 - margin of safety))
  HOLD       price between buy-below and sell-above, quality acceptable: keep if owned, don't chase
  SELL       price >= sell-above (max(bull value, base x (1 + sell premium))) OR quality has broken
             down (critical failure / score below sell threshold): exit or trim if held
  AVOID      looks cheap but fails the quality gate (possible value trap) - do not buy
  NO SIGNAL  data is stale/incomplete/inconsistent, too few quality checks could be judged,
             or no valuation model applies
"""
from __future__ import annotations


def valuation_status(price: float, base: float, band: float) -> str:
    mos = (base - price) / base
    if mos >= band:
        return "UNDERVALUED"
    if mos <= -band:
        return "OVERVALUED"
    return "FAIRLY VALUED"


def _no_signal(reasons):
    return {"signal": "NO SIGNAL", "status": "UNKNOWN", "confidence": "n/a", "reasons": reasons, "levels": {}}


def decide(price: float, valuation: dict, quality: dict, dq_issues: list[dict], s: dict, oe: dict | None = None,
           provisional: bool = False, years: int | None = None, trend: dict | None = None) -> dict:
    d = _decide(price, valuation, quality, dq_issues, s, oe, provisional, trend)
    if provisional and d["signal"] != "NO SIGNAL":
        d["provisional"] = True
        d["confidence"] = "provisional"
        d["reasons"].insert(0, f"PROVISIONAL: only {years} year(s) of statements; valued on zero growth. "
                               "Treat as a screen, not a decision, until more years are loaded")
    return d


def _decide(price, valuation, quality, dq_issues, s, oe, provisional, trend=None):
    sig = s["signal"]
    reasons: list[str] = []
    expensive = False
    errors = [i for i in dq_issues if i["level"] == "error"]
    if errors:
        return _no_signal([f"Data quality: {e['message']}" for e in errors])
    # A score built from a few checks is not a quality judgement: missing checks are excluded, so require coverage.
    need = sig.get("min_check_coverage_provisional", 0.5) if provisional else sig["min_check_coverage"]
    if quality["score"] is None or quality["coverage"] < need:
        return _no_signal([f"Only {quality['evaluated']}/{quality['total']} quality checks could be judged "
                           f"(need {need:.0%}); not assessed: {', '.join(quality['not_assessed'])}"])
    q_ok = quality["score"] >= sig["min_quality_score"] and not quality["critical_failures"]
    q_broken = quality["score"] < sig["sell_quality_score"] or bool(quality["critical_failures"])
    if not valuation.get("available"):
        if q_broken or valuation.get("value_destroying"):
            return {"signal": "AVOID", "status": "UNKNOWN", "confidence": "low", "levels": {},
                    "reasons": [valuation.get("reason", "no valuation"),
                                "Quality checklist failed" if q_broken else "Returns below cost of equity"]}
        return _no_signal([valuation.get("reason", "no valuation model applies")])

    cases = valuation["cases"]
    bear, base, bull = cases["bear"]["value"], cases["base"]["value"], cases["bull"]["value"]
    if base <= 0:  # defensive: valuation modules already refuse this, never divide by it
        return _no_signal(["Base-case value is not positive"])
    buy_below = base * (1 - sig["margin_of_safety"])
    sell_above = max(bull, base * (1 + sig["sell_premium"]))
    mos = (base - price) / base
    status = valuation_status(price, base, sig["fair_band"])

    if q_broken:
        detail = ", ".join(quality["critical_failures"]) or f"score {quality['score']:.0%} < {sig['sell_quality_score']:.0%}"
        if price <= buy_below:
            signal = "AVOID"
            reasons.append(f"Price is below buy level but business quality fails ({detail}): likely value trap")
        else:
            signal = "SELL"
            reasons.append(f"Business-quality thesis broken ({detail})")
    elif price <= buy_below:
        if q_ok:
            signal = "BUY"
            reasons.append(f"Price {price:,.2f} <= buy-below {buy_below:,.2f} ({sig['margin_of_safety']:.0%} margin of safety on base value {base:,.2f})")
            reasons.append(f"Quality checklist {quality['passed']}/{quality['evaluated']} judged checks passed, no critical failures")
        else:
            signal = "AVOID"
            reasons.append(f"Price below buy level but quality {quality['score']:.0%} < required {sig['min_quality_score']:.0%}")
    elif price >= sell_above and provisional:
        # A zero-growth value cannot prove a growing company is too expensive; only that it is not cheap.
        signal = "HOLD"
        reasons.append(f"Price {price:,.2f} is above even the steady-growth value {sell_above:,.2f}: the market is "
                       "pricing growth that 1-2 years of data cannot verify. Not a buy; load more years before any SELL")
    elif price >= sell_above:
        weakening = []
        if not q_ok:
            weakening.append(f"quality {quality['score']:.0%} below {sig['min_quality_score']:.0%}")
        if trend and trend.get("verdict") == "DETERIORATING":
            weakening.append(f"business trend deteriorating ({trend.get('as_of', 'latest quarter')})")
        if weakening or not sig.get("sell_requires_weakness", True):
            signal = "SELL"
            reasons.append(f"Price {price:,.2f} >= sell-above {sell_above:,.2f} (beyond bull-case value)"
                           + (f" and the business is weakening: {'; '.join(weakening)}" if weakening else ""))
        else:
            signal = "HOLD"
            expensive = True
            reasons.append(f"Expensive: price {price:,.2f} is above the bull-case value {sell_above:,.2f}, but the business "
                           "is sound (quality passes, trend not deteriorating). Hold, do not add; "
                           "sell only if the business weakens")
    else:
        signal = "HOLD"
        reasons.append(f"Price {price:,.2f} is between buy-below {buy_below:,.2f} and sell-above {sell_above:,.2f}")
        if not q_ok:
            reasons.append(f"Quality {quality['score']:.0%} below BUY threshold: do not add")

    # Confidence: wide bear-bull range or a terminal-value-dominated DCF means low precision.
    spread = (bull - bear) / base if base else 99
    term = cases["base"].get("terminal_share")
    conf = "high"
    if spread > 1.0 or (term and term > 0.75) or valuation["method"] == "justified_pb":
        conf = "low"
    elif spread > 0.6 or (term and term > 0.65) or any(i["level"] == "warning" for i in dq_issues):
        conf = "medium"
    imputed = (oe or {}).get("imputed_in_window") or []
    if imputed:
        conf = "low"
        reasons.append(f"Valuation uses estimated inputs ({'; '.join(imputed)}): confidence capped at low")
    if signal == "BUY" and trend and trend.get("verdict") == "DETERIORATING":
        reasons.append("Latest quarter deteriorating: check whether the weakness is temporary before buying")
        conf = "low" if conf == "low" else "medium"
    if quality["not_assessed"]:
        reasons.append(f"Not assessed (missing data, excluded from score): {', '.join(quality['not_assessed'])}")
    if term and term > 0.65:
        reasons.append(f"{term:.0%} of base value comes from the terminal value: sensitive to long-run assumptions")

    # BUY gates (model 2.1, Accelya review): a BUY must survive pessimistic inputs, not just the base case.
    if signal == "BUY":
        gates = []
        if conf == "low" and price > bear:
            gates.append(f"confidence is low and the price is above the bear-case value {bear:,.2f}")
        names = {c["name"]: c["passed"] for c in quality.get("checks", [])}
        if names.get("EPS growth (CAGR)") is False and names.get("Revenue growth (CAGR)") is False:
            gates.append("both growth checks fail")
        cons = valuation.get("conservative")
        if cons and cons.get("value") and price > cons["value"]:
            gates.append(f"price {price:,.2f} is above the value at a conservative {cons['growth']:.0%} growth "
                         f"({cons['value']:,.2f})")
        if names.get("Dividend sustainable") is False:
            gates.append("dividend is being paid out of the balance sheet")
        if gates:
            signal = "HOLD"
            reasons.insert(0, "Capped at HOLD (watch, not buy): " + "; ".join(gates))

    return {
        "signal": signal, "status": status, "confidence": conf, "reasons": reasons, "expensive": expensive,
        "levels": {"bear_value": bear, "fair_value": base, "bull_value": bull, "target": base,
                   "buy_below": buy_below, "sell_above": sell_above, "margin_of_safety": mos,
                   "upside_to_target": base / price - 1},
    }
