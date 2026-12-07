"""Groww Trade API price adapter (pip install growwapi; needs an active Groww API subscription).

Auth, in order of preference:
  GROWW_ACCESS_TOKEN                 - token generated on the Groww API page (expires daily)
  GROWW_API_KEY + GROWW_API_SECRET   - SDK generates a token (approval flow per Groww docs)
Groww does not supply fundamentals; statements still come from the fundamentals provider."""
from __future__ import annotations

import os
from datetime import datetime, timezone

from ..models import PriceQuote
from .base import ProviderError


class GrowwPriceProvider:
    name = "groww"

    def __init__(self):
        try:
            from growwapi import GrowwAPI
        except ImportError as e:
            raise ProviderError("growwapi not installed: pip install growwapi") from e
        token = os.environ.get("GROWW_ACCESS_TOKEN")
        if not token:
            key, secret = os.environ.get("GROWW_API_KEY"), os.environ.get("GROWW_API_SECRET")
            if not (key and secret):
                raise ProviderError("Set GROWW_ACCESS_TOKEN, or GROWW_API_KEY and GROWW_API_SECRET, in .env")
            try:
                token = GrowwAPI.get_access_token(api_key=key, secret=secret)
            except Exception as e:
                raise ProviderError(f"Groww token generation failed: {e}") from e
        self.client = GrowwAPI(token)

    def get_price(self, symbol: str, exchange: str = "NSE") -> PriceQuote:
        c = self.client
        exch = exchange.upper()
        key = f"{exch}_{symbol.upper()}"
        try:
            resp = c.get_ltp(segment=c.SEGMENT_CASH, exchange_trading_symbols=(key,))
            price = resp.get(key) if isinstance(resp, dict) else None
            if price is None:  # fall back to full quote
                q = c.get_quote(exchange=getattr(c, f"EXCHANGE_{exch}"), segment=c.SEGMENT_CASH,
                                trading_symbol=symbol.upper())
                price = q.get("last_price")
        except Exception as e:
            raise ProviderError(f"Groww quote failed for {key}: {e}") from e
        if price is None:
            raise ProviderError(f"Groww returned no price for {key}")
        return PriceQuote(price=float(price), as_of=datetime.now(timezone.utc), source="groww (LTP)")
