"""Hand-entered or filing-reconciled data: data/manual/<SYMBOL>.json (see data/manual/EXAMPLE.json).
Use this to override vendor numbers with figures you checked against NSE/BSE annual reports."""
from __future__ import annotations

import json
from pathlib import Path

from ..config import PROJECT_ROOT
from ..models import CompanyFundamentals, PriceQuote
from .base import ProviderError

MANUAL_DIR = PROJECT_ROOT / "data" / "manual"


class ManualProvider:
    name = "manual"

    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory) if directory else MANUAL_DIR

    def _load(self, symbol: str) -> dict:
        path = self.directory / f"{symbol.upper()}.json"
        if not path.exists():
            raise ProviderError(f"No manual data file {path}")
        return json.loads(path.read_text())

    def get_fundamentals(self, symbol: str, exchange: str = "NSE") -> CompanyFundamentals:
        d = self._load(symbol)
        d.setdefault("exchange", exchange)
        d.setdefault("source", f"manual:{symbol.upper()}.json")
        return CompanyFundamentals.from_dict(d)

    def get_price(self, symbol: str, exchange: str = "NSE") -> PriceQuote:
        d = self._load(symbol)
        if "price" not in d:
            raise ProviderError(f"Manual file for {symbol} has no 'price' block")
        return PriceQuote.from_dict(d["price"])
