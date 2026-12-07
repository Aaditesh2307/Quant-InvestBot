"""Fundamentals from NSE XBRL filings already ingested with `investbot nse-ingest` (no network here).

Annual figures come from any filing that contains a ~12-month duration (annual results, or the
year-to-date column of a 4th-quarter filing) and balance-sheet instants at that year end.
When several filings report the same fact (restatements, re-filings), the most recently
disseminated value wins and the disagreement is noted."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

from ..config import PROJECT_ROOT
from ..models import AnnualFinancials, CompanyFundamentals
from ..nse import series
from ..nse import store as nse_store
from ..nse.mapping import FINANCIAL_FORMATS
from .base import ProviderError

ANNUAL_DAYS = (350, 380)


class NSEXBRLProvider:
    name = "nse"

    def __init__(self, db_path=None):
        self.db_path = db_path or PROJECT_ROOT / "data" / "investbot.db"

    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        nse_store.init(conn)
        return conn

    def get_fundamentals(self, symbol: str, exchange: str = "NSE") -> CompanyFundamentals:
        conn = self._conn()
        try:
            sr = series.load(conn, symbol)
        except series.NoFilings as e:
            raise ProviderError(str(e)) from None
        f = from_series(sr)
        notes = f.notes
        company = next(iter(sr.filings.values()))["company_name"]
        missing_files = conn.execute("SELECT COUNT(*) FROM nse_missing_files WHERE company_name=?", (company,)).fetchone()[0]
        if missing_files:
            notes.append(f"{missing_files} listed filing(s) for this company had no XBRL file on NSE.")
        conn.close()
        return f


def _industry(sr) -> str | None:
    from ..nse.universe import industry
    return industry(getattr(sr, "company", None), sr.symbol)


def _sector(sr) -> str | None:
    """The valuation model's sector label: cyclical buckets for commodity / utility industries, else the industry."""
    from ..nse.universe import CYCLICAL
    ind = _industry(sr)
    return CYCLICAL.get(ind, ind) if ind else None


def from_series(sr) -> CompanyFundamentals:
    """Annual statements (newest first) from an already-loaded Series."""
    notes = sr.notes
    annuals = []
    for start, end in sr.durations():
        if not ANNUAL_DAYS[0] <= series.days(start, end) <= ANNUAL_DAYS[1]:
            continue
        a = _to_annual(date.fromisoformat(end), sr.flow(start, end), sr.stock(end), sr.fmt,
                       consolidated=sr.consolidated, notes=notes)
        a.filed_at = sr.filed_for(end)
        annuals.append(a)
    if sr.restated:
        notes.append(f"Values differed between filings (latest used): {', '.join(sorted(sr.restated))}")
    return CompanyFundamentals(
        symbol=sr.symbol, exchange="NSE", name=sr.name, sector=_sector(sr), industry=_industry(sr), currency="INR",
        annuals=annuals, source="nse-xbrl", basis=f"{'consolidated' if sr.consolidated else 'standalone'} (NSE XBRL)",
        fetched_at=datetime.now(timezone.utc),
        company_type="financial" if sr.fmt in FINANCIAL_FORMATS else "non_financial", notes=notes,
    )


def _owners_profit(d: dict, consolidated: bool, end: date, notes: list) -> float | None:
    """Owners' share of profit. Filers sometimes leave the owners' line as 0.00 (verified: Schaeffler FY2024
    consolidated reports owners' profit 0.00 against total profit Rs 939 cr). Only an empty/zero owners' line is
    repaired: a NON-zero line that differs from the total is legitimate (verified: PNB's owners' profit
    Rs 13,491 cr exceeds its total Rs 12,797 cr because it includes the share of associates' profit)."""
    total, parent, nci = d.get("net_income_total"), d.get("net_income_parent"), d.get("net_income_minority")
    if not consolidated or (parent is None and total is not None and not nci):
        return total
    if total and (parent is None or parent == 0) and abs(total - (nci or 0.0)) > 0.01 * abs(total):
        notes.append(f"FY{end.year}: owners' profit {'not filed' if parent is None else f'filed as {parent / 1e7:,.0f} cr'} but total {total / 1e7:,.0f} cr "
                     f"- minority {(nci or 0) / 1e7:,.0f} cr; used total - minority")
        return total - (nci or 0.0)
    return parent


def _shares(d: dict, ni: float | None, end: date, notes: list) -> float | None:
    """Period-end shares = paid-up capital / face value. Cross-checked against profit / basic EPS (weighted
    average shares), which is also the fallback when face value is filed as 0 (verified: DIC India FY2024
    filed face value 0.00; 19.54 cr / Rs 21.29 = 91.8 lakh shares, matching its 91.79 lakh)."""
    paid, face, eps = d.get("paid_up_capital"), d.get("face_value"), d.get("basic_eps")
    from_capital = paid / face if paid and face else None
    from_eps = ni / eps if (ni and eps and abs(eps) > 0.01 and (ni > 0) == (eps > 0)) else None
    if from_capital is None and from_eps:
        notes.append(f"FY{end.year}: face value not filed; shares = profit / EPS = {from_eps / 1e5:,.2f} lakh")
        return from_eps
    if from_capital and from_eps and abs(from_capital / from_eps - 1) > 0.15:
        notes.append(f"FY{end.year}: share count from capital ({from_capital / 1e5:,.1f} lakh) differs from profit/EPS "
                     f"({from_eps / 1e5:,.1f} lakh) by {from_capital / from_eps - 1:+.0%}: split, bonus, buyback "
                     "or partly-paid shares? Using capital-based count; verify")
    return from_capital


def _to_annual(end: date, d: dict, i: dict, fmt: str, consolidated: bool, notes: list) -> AnnualFinancials:
    ni = _owners_profit(d, consolidated, end, notes)
    shares = _shares(d, ni, end, notes)
    deps = d.get("diluted_eps")
    diluted = ni / deps if (ni and deps and abs(deps) > 0.01 and (ni > 0) == (deps > 0)) else None
    if diluted and shares and not 1.0 <= diluted / shares <= 1.25:
        diluted = None   # outside a plausible dilution range: weighted-average or unit noise, not dilution
    exc = d.get("exceptional")
    pretax, tax = d.get("pretax_income"), d.get("tax_provision")
    rate = min(max(tax / pretax, 0.0), 0.40) if (pretax and tax is not None and pretax > 0) else 0.25
    unusual = exc * (1 - rate) if exc is not None else None    # after-tax one-off (+gain / -loss)

    a = AnnualFinancials(period_end=end, revenue=d.get("revenue"), interest_expense=d.get("interest_expense"),
                         pretax_income=pretax, tax_provision=tax, net_income=ni, unusual_items=unusual,
                         depreciation=d.get("depreciation"), shares_outstanding=shares, diluted_shares=diluted,
                         change_in_working_capital=d.get("change_in_working_capital"),
                         operating_cash_flow=d.get("operating_cash_flow"),
                         capex=abs(d["capex"]) if d.get("capex") is not None else None,
                         dividends_paid=abs(d["dividends_paid"]) if d.get("dividends_paid") is not None else None,
                         lease_payments=abs(d["lease_payments"]) if d.get("lease_payments") is not None else None)
    if fmt == "BANKING":
        cap, res = i.get("capital"), i.get("reserves")
        a.common_equity = cap + res if (cap is not None and res is not None) else None
        a.total_assets, a.minority_interest, a.total_debt = i.get("total_assets"), i.get("minority_interest"), i.get("total_debt")
    else:
        pbe, fin, oth = d.get("pbt_before_exceptional"), d.get("interest_expense"), d.get("other_income")
        if pbe is not None and fin is not None:
            a.ebit = pbe + fin
            a.operating_income = a.ebit - (oth or 0.0)   # core operations, excluding treasury/other income
        for k in ("total_assets", "total_liabilities", "minority_interest", "current_assets",
                  "current_liabilities", "cash_and_investments", "net_ppe", "goodwill_intangibles", "total_debt"):
            setattr(a, k, i.get(k))
        eq_parent, eq_total = i.get("common_equity_parent"), i.get("total_equity")
        a.common_equity = eq_parent if eq_parent else (
            eq_total - (a.minority_interest or 0.0) if eq_total is not None else None)
    if a.total_liabilities is None and None not in (a.total_assets, a.common_equity):
        # Identity, not an estimate: assets = liabilities + owners' equity + minority interest
        a.total_liabilities = a.total_assets - a.common_equity - (a.minority_interest or 0.0)
    return a
