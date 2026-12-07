"""Zerodha Kite Connect price adapter (pip install kiteconnect). Needs KITE_API_KEY and a daily
KITE_ACCESS_TOKEN produced by the Kite login flow."""
from __future__ import annotations

import os
from datetime import datetime, timezone

from ..models import PriceQuote
from .base import ProviderError


class KitePriceProvider:
    name = "kite"

    def __init__(self):
        try:
            from kiteconnect import KiteConnect
        except ImportError as e:
            raise ProviderError("kiteconnect not installed: pip install kiteconnect") from e
        key, token = os.environ.get("KITE_API_KEY"), os.environ.get("KITE_ACCESS_TOKEN")
        if not (key and token):
            raise ProviderError("Set KITE_API_KEY and KITE_ACCESS_TOKEN in .env")
        self.kite = KiteConnect(api_key=key)
        self.kite.set_access_token(token)

    def get_price(self, symbol: str, exchange: str = "NSE") -> PriceQuote:
        inst = f"{exchange.upper()}:{symbol.upper()}"
        try:
            data = self.kite.ltp([inst])[inst]
        except Exception as e:
            raise ProviderError(f"Kite LTP failed for {inst}: {e}") from e
        return PriceQuote(price=float(data["last_price"]), as_of=datetime.now(timezone.utc), source="kite (LTP)")
