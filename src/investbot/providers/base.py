"""Provider interfaces. The analysis engine never imports a vendor SDK; swap Groww/Kite/yfinance freely."""
from __future__ import annotations

from typing import Protocol

from ..models import CompanyFundamentals, PriceQuote


class ProviderError(RuntimeError):
    pass


class TransientError(ProviderError):
    """Temporary failure (rate limit, timeout). The caller should NOT record a NO SIGNAL over an earlier good
    rating; retry later instead."""


class FundamentalsProvider(Protocol):
    name: str

    def get_fundamentals(self, symbol: str, exchange: str = "NSE") -> CompanyFundamentals: ...


class PriceProvider(Protocol):
    name: str

    def get_price(self, symbol: str, exchange: str = "NSE") -> PriceQuote: ...


def get_fundamentals_provider(name: str) -> FundamentalsProvider:
    if name == "yfinance":
        from .yfinance_provider import YFinanceProvider
        return YFinanceProvider()
    if name == "manual":
        from .manual_provider import ManualProvider
        return ManualProvider()
    if name == "nse":
        from .nse_provider import NSEXBRLProvider
        return NSEXBRLProvider()
    raise ProviderError(f"Unknown fundamentals provider '{name}' (use nse, yfinance or manual)")


def get_price_provider(name: str) -> PriceProvider:
    if name == "nse":
        from .nse_bhavcopy import NSEBhavcopyProvider
        return NSEBhavcopyProvider()
    if name == "yfinance":
        from .yfinance_provider import YFinanceProvider
        return YFinanceProvider()
    if name == "groww":
        from .groww_provider import GrowwPriceProvider
        return GrowwPriceProvider()
    if name == "kite":
        from .kite_provider import KitePriceProvider
        return KitePriceProvider()
    if name == "manual":
        from .manual_provider import ManualProvider
        return ManualProvider()
    raise ProviderError(f"Unknown price provider '{name}' (use nse, yfinance, groww, kite or manual)")
