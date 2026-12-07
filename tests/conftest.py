from datetime import date, datetime, timezone

import pytest

from investbot.config import load_settings
from investbot.models import AnnualFinancials, CompanyFundamentals, PriceQuote

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)


def make_year(fy: int, scale: float) -> AnnualFinancials:
    """A steady, high-quality fictional business growing ~10%/yr. Units: INR."""
    rev = 1000e7 * scale
    return AnnualFinancials(
        period_end=date(fy, 3, 31), revenue=rev, gross_profit=rev * 0.5, operating_income=rev * 0.2, ebit=rev * 0.2,
        interest_expense=rev * 0.005, pretax_income=rev * 0.195, tax_provision=rev * 0.05, net_income=rev * 0.15,
        depreciation=rev * 0.03, total_assets=rev * 1.0, total_liabilities=rev * 0.4, current_assets=rev * 0.5,
        current_liabilities=rev * 0.25, common_equity=rev * 0.58, minority_interest=rev * 0.02, preferred_equity=0.0,
        total_debt=rev * 0.1, cash_and_investments=rev * 0.1, net_ppe=rev * 0.3, goodwill_intangibles=rev * 0.02,
        shares_outstanding=100e6, operating_cash_flow=rev * 0.17, capex=rev * 0.05,
        change_in_working_capital=-rev * 0.01, dividends_paid=rev * 0.15 * 0.4,
    )


def make_company(years=5, sector="Consumer Defensive", industry="Household Products") -> CompanyFundamentals:
    annuals = [make_year(2026 - i, 1.1 ** -i) for i in range(years)]
    return CompanyFundamentals(symbol="TESTCO", exchange="NSE", name="Test Co Ltd", sector=sector, industry=industry,
                               currency="INR", annuals=annuals, source="test", basis="consolidated", fetched_at=NOW)


def quote(price: float, days_old: int = 0) -> PriceQuote:
    from datetime import timedelta
    return PriceQuote(price=price, as_of=NOW - timedelta(days=days_old), source="test")


@pytest.fixture
def settings():
    return load_settings()


@pytest.fixture
def company():
    return make_company()
