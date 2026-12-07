"""Best available source per company: official NSE XBRL annual results when they are recent, otherwise
Yahoo Finance (labelled unverified). Importing newer NSE annual results switches a company over automatically."""
from __future__ import annotations

from datetime import date

from .base import ProviderError


class AutoProvider:
    name = "auto"

    def __init__(self, store, settings: dict):
        from .nse_provider import NSEXBRLProvider
        self.store, self.settings = store, settings
        self.nse = NSEXBRLProvider(store.path)
        self._yf = None

    def _yahoo(self):
        if self._yf is None:
            from . import get_fundamentals_provider
            self._yf = get_fundamentals_provider("yfinance")
        return self._yf

    def get_fundamentals(self, symbol: str, exchange: str = "NSE"):
        why = "no NSE filings imported"
        try:
            f = self.nse.get_fundamentals(symbol, exchange)
            if f.annuals:
                age = (date.today() - f.annuals[0].period_end).days
                if age <= self.settings["data"]["max_statement_age_days"]:
                    return f
                why = f"latest NSE annual results are {age} days old ({f.annuals[0].period_end})"
            else:
                why = "only quarterly NSE filings imported (no annual results)"
        except ProviderError:
            pass
        days = self.settings["data"]["fundamentals_cache_days"]
        f = self.store.cached_fundamentals(symbol, exchange, "yfinance", days)
        if f is None:
            try:
                f = self._yahoo().get_fundamentals(symbol, exchange)
            except ProviderError as e:
                raise ProviderError(f"{e} (and {why})") from None
            self.store.save_fundamentals(f, "yfinance")
        f.notes.insert(0, f"Source: Yahoo Finance (unverified) because {why}. Import NSE annual results to replace it.")
        return f
