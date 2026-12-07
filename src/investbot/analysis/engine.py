"""Pure orchestration: (fundamentals, price, settings, run time) -> result dict.
No I/O here, so identical inputs always give identical outputs.

One gate: data quality runs first. Any error-level issue stops valuation, quality scoring and the
signal (NO SIGNAL), so later stages never have to guess around missing inputs. Reported facts
(history, per-share book values) are still shown for diagnosis."""
from __future__ import annotations

from datetime import datetime, timezone

from ..models import CompanyFundamentals, PriceQuote
from . import metrics, owner_earnings, quality, signals, valuation


def analyze(f: CompanyFundamentals, price: PriceQuote, settings: dict, now: datetime | None = None,
            trend: dict | None = None) -> dict:
    """trend (optional): {"verdict", "score", "as_of", "against", "sequential"} from analysis.trends: the
    business's recent direction. Used only by the SELL rule (overvalued + deteriorating) and the reasons."""
    now = now or datetime.now(timezone.utc)
    v, q = settings["valuation"], settings["quality"]
    dq = quality.data_quality(f, price, settings, now)
    blocking = [i for i in dq if i["level"] == "error"]

    hist = metrics.history(f) if f.annuals else []
    growth = metrics.growth_profile(hist) if hist else {}
    latest = f.annuals[0] if f.annuals else None
    per_share = metrics.balance_sheet_per_share(latest) if latest else {}

    risk = valuation.risk_profile(hist, growth, v, f.sector) if hist else None
    if risk:  # per-company cost of equity and horizon; everything downstream reads the effective settings
        v = {**v, "discount_rate": risk["discount_rate"], "high_growth_years": risk["high_growth_years"],
             "fade_years": risk["fade_years"]}
    oe, fscore, reverse_g = None, None, None
    provisional = not blocking and len(f.annuals) < settings["data"]["min_years"]
    if blocking:
        val = {"available": False, "reason": "not run: data-quality errors (see above)"}
        qual = quality.skipped("data-quality errors")
    else:
        if f.is_financial:
            # book value per DILUTED share attributable to shareholders (review: dilution was ignored)
            val = valuation.justified_pb_scenarios(per_share.get("bvps_diluted") or per_share.get("bvps"), growth, v)
        else:
            oe = owner_earnings.compute(f, v["normalize_years"])
            val = (valuation.provisional_scenarios(oe, latest.shares_outstanding, v) if provisional
                   else valuation.owner_earnings_scenarios(oe, latest.shares_outstanding, growth, v,
                                                           (risk or {}).get("tier", "default")))
        qual = quality.buffett_checklist(hist, growth, oe, q, f.is_financial)
        fscore = quality.piotroski(hist, f)
        norm = val.get("normalized_oe_per_share")
        if norm:
            reverse_g = valuation.reverse_dcf(price.price, norm, v["discount_rate"], v["terminal_growth"],
                                              v["high_growth_years"], v["fade_years"])
    decision = signals.decide(price.price, val, qual, dq, settings, oe, provisional=provisional,
                              years=len(f.annuals), trend=trend)

    return {
        "model_version": settings.get("model_version"),
        "run_at": now.isoformat(),
        "company": _company(f, latest),
        "price": price.to_dict(),
        "data_quality": dq,
        "history": hist,
        "growth": growth,
        "per_share": per_share,
        "multiples": metrics.market_multiples(price.price, hist[0], per_share, val.get("normalized_oe_per_share")) if hist else {},
        "owner_earnings": oe,
        "valuation": val,
        "reverse_dcf_growth": reverse_g,
        "risk": risk,
        "trend": trend,
        "cross_checks": {**valuation.cross_checks(hist[0]["eps"] if hist else None,
                                                  per_share.get("tangible_bvps_diluted") or per_share.get("bvps"),
                                                  val.get("normalized_oe_per_share"), v["discount_rate"]),
                         "tangible_book_value_per_diluted_share": per_share.get("tangible_bvps_diluted")},
        "quality": qual,
        "piotroski": fscore,
        "decision": decision,
        "assumptions": settings,
    }


def _company(f: CompanyFundamentals | None, latest) -> dict:
    return {"symbol": f.symbol, "exchange": f.exchange, "name": f.name, "sector": f.sector,
            "industry": f.industry, "currency": f.currency, "is_financial": f.is_financial,
            "basis": f.basis, "source": f.source, "fetched_at": f.fetched_at.isoformat(),
            "latest_period": latest.period_end.isoformat() if latest else None, "notes": f.notes}


def failed_result(symbol: str, exchange: str, stage: str, reason: str, settings: dict,
                  now: datetime | None = None) -> dict:
    """Same shape as analyze(), for a symbol whose data could not be fetched or analyzed.
    Every symbol in a run gets a recorded outcome; nothing disappears silently."""
    now = now or datetime.now(timezone.utc)
    msg = f"{stage} failed: {reason}"
    return {
        "failed": True, "model_version": settings.get("model_version"), "run_at": now.isoformat(),
        "company": {"symbol": symbol.upper(), "exchange": exchange.upper(), "name": symbol.upper(), "sector": None,
                    "industry": None, "currency": None, "is_financial": None, "basis": None, "source": None,
                    "fetched_at": None, "latest_period": None, "notes": []},
        "price": {"price": None, "as_of": None, "source": None, "currency": None},
        "data_quality": [{"level": "error", "code": f"{stage}_failed", "message": msg}],
        "history": [], "growth": {}, "per_share": {}, "multiples": {}, "owner_earnings": None,
        "valuation": {"available": False, "reason": msg}, "reverse_dcf_growth": None, "cross_checks": {},
        "quality": quality.skipped(msg), "piotroski": None,
        "decision": {"signal": "NO SIGNAL", "status": "UNKNOWN", "confidence": "n/a", "reasons": [msg], "levels": {}},
        "assumptions": settings,
    }
