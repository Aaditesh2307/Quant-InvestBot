"""Normalized domain models. Providers convert vendor data into these; analysis only reads these."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
from typing import Any

FINANCIAL_SECTORS = {"financial services", "financial", "banks", "insurance"}


@dataclass
class AnnualFinancials:
    """One fiscal year. Money in the reporting currency (absolute units); capex is a positive outflow."""
    period_end: date
    # income statement
    revenue: float | None = None
    gross_profit: float | None = None
    operating_income: float | None = None
    ebit: float | None = None
    interest_expense: float | None = None
    pretax_income: float | None = None
    tax_provision: float | None = None
    net_income: float | None = None          # attributable to common shareholders
    unusual_items: float | None = None       # one-off gains(+)/losses(-) inside net income, after tax
    depreciation: float | None = None
    # balance sheet
    total_assets: float | None = None
    total_liabilities: float | None = None   # excludes minority interest
    current_assets: float | None = None
    current_liabilities: float | None = None
    common_equity: float | None = None
    minority_interest: float | None = None
    preferred_equity: float | None = None
    total_debt: float | None = None
    cash_and_investments: float | None = None
    net_ppe: float | None = None
    goodwill_intangibles: float | None = None
    shares_outstanding: float | None = None
    diluted_shares: float | None = None   # weighted diluted shares = owners' profit / diluted EPS (when filed)
    # cash flow
    operating_cash_flow: float | None = None
    capex: float | None = None
    change_in_working_capital: float | None = None  # cash-flow sign: negative = cash absorbed
    dividends_paid: float | None = None              # positive outflow
    lease_payments: float | None = None              # positive outflow (principal + interest on leases)
    filed_at: str | None = None                      # when the exchange published it (point-in-time backtests)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["period_end"] = self.period_end.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AnnualFinancials":
        known = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in known}
        kw["period_end"] = date.fromisoformat(str(d["period_end"])[:10])
        return cls(**kw)


@dataclass
class PriceQuote:
    price: float
    as_of: datetime
    source: str
    currency: str = "INR"
    shares_outstanding: float | None = None   # current share count from the price feed, if it provides one

    def to_dict(self) -> dict[str, Any]:
        return {"price": self.price, "as_of": self.as_of.isoformat(), "source": self.source, "currency": self.currency,
                "shares_outstanding": self.shares_outstanding}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PriceQuote":
        return cls(price=float(d["price"]), as_of=datetime.fromisoformat(d["as_of"]), source=d["source"],
                   currency=d.get("currency", "INR"), shares_outstanding=d.get("shares_outstanding"))


@dataclass
class CompanyFundamentals:
    symbol: str
    exchange: str
    name: str
    sector: str | None
    industry: str | None
    currency: str
    annuals: list[AnnualFinancials]          # newest first
    source: str
    basis: str                               # consolidated / standalone / unknown
    fetched_at: datetime
    shares_outstanding_latest: float | None = None  # from the quote/profile feed, for cross-checking
    reported_bvps: float | None = None              # provider's own book value/share, for cross-checking
    company_type: str | None = None                 # "financial" / "non_financial": overrides sector detection
    notes: list[str] = field(default_factory=list)

    @property
    def sector_known(self) -> bool:
        return bool(self.company_type or self.sector or self.industry)

    @property
    def is_financial(self) -> bool:
        if self.company_type:
            return self.company_type == "financial"
        s = (self.sector or "").lower()
        i = (self.industry or "").lower()
        return s in FINANCIAL_SECTORS or any(k in i for k in ("bank", "insurance", "credit services", "capital markets"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "exchange": self.exchange, "name": self.name, "sector": self.sector,
            "industry": self.industry, "currency": self.currency, "source": self.source, "basis": self.basis,
            "fetched_at": self.fetched_at.isoformat(), "shares_outstanding_latest": self.shares_outstanding_latest,
            "reported_bvps": self.reported_bvps, "company_type": self.company_type, "notes": self.notes, "annuals": [a.to_dict() for a in self.annuals],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CompanyFundamentals":
        annuals = sorted((AnnualFinancials.from_dict(a) for a in d["annuals"]), key=lambda a: a.period_end, reverse=True)
        return cls(
            symbol=d["symbol"], exchange=d.get("exchange", "NSE"), name=d.get("name", d["symbol"]),
            sector=d.get("sector"), industry=d.get("industry"), currency=d.get("currency", "INR"),
            annuals=annuals, source=d.get("source", "manual"), basis=d.get("basis", "unknown"),
            fetched_at=datetime.fromisoformat(d["fetched_at"]) if d.get("fetched_at") else datetime.now(),
            shares_outstanding_latest=d.get("shares_outstanding_latest"),
            reported_bvps=d.get("reported_bvps"), company_type=d.get("company_type"), notes=list(d.get("notes", [])),
        )
