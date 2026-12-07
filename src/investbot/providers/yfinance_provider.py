"""Free fundamentals + delayed prices via Yahoo Finance. Good for an MVP; reconcile against NSE filings
before trusting a number for a real decision (no filing dates, no restatement history)."""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone

from ..models import AnnualFinancials, CompanyFundamentals, PriceQuote
from .base import ProviderError, TransientError

_RATE_WORDS = ("too many requests", "rate limit", "429", "timed out", "timeout")
_backoff_until = [0.0]          # shared across worker threads: one rate-limit pauses everyone
_backoff_lock = threading.Lock()


def _call(fn, what: str, retries: int = 3):
    """Run a Yahoo call; on rate-limit/timeout wait (10s, 30s, 90s, shared by all threads) and retry."""
    for attempt in range(retries + 1):
        wait = _backoff_until[0] - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            return fn()
        except Exception as e:
            msg = str(e).lower()
            if not any(w in msg for w in _RATE_WORDS):
                raise
            if attempt == retries:
                raise TransientError(f"{what}: Yahoo rate limit / timeout, retry later ({e})") from e
            with _backoff_lock:
                _backoff_until[0] = max(_backoff_until[0], time.time() + 10 * 3 ** attempt)

SUFFIX = {"NSE": ".NS", "BSE": ".BO"}


def _yahoo_symbol(symbol: str, exchange: str) -> str:
    if "." in symbol:
        return symbol
    return symbol.upper() + SUFFIX.get(exchange.upper(), ".NS")


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _pick(frame, col, *labels) -> float | None:
    if frame is None or frame.empty or col not in frame.columns:
        return None
    for label in labels:
        if label in frame.index:
            v = _num(frame.at[label, col])
            if v is not None:
                return v
    return None


def _abs(v: float | None) -> float | None:
    return None if v is None else abs(v)


MONEY_FIELDS = ("revenue", "gross_profit", "operating_income", "ebit", "interest_expense", "pretax_income",
                "tax_provision", "net_income", "unusual_items", "depreciation", "total_assets", "total_liabilities", "current_assets",
                "current_liabilities", "common_equity", "minority_interest", "preferred_equity", "total_debt",
                "cash_and_investments", "net_ppe", "goodwill_intangibles", "operating_cash_flow", "capex",
                "change_in_working_capital", "dividends_paid")


def _scale_money(a: AnnualFinancials, rate: float) -> None:
    for k in MONEY_FIELDS:
        v = getattr(a, k)
        if v is not None:
            setattr(a, k, v * rate)


class YFinanceProvider:
    name = "yfinance"

    def _ticker(self, symbol: str, exchange: str):
        try:
            import yfinance as yf
        except ImportError as e:  # pragma: no cover
            raise ProviderError("yfinance not installed: pip install yfinance") from e
        return yf.Ticker(_yahoo_symbol(symbol, exchange))

    def get_fundamentals(self, symbol: str, exchange: str = "NSE") -> CompanyFundamentals:
        t = self._ticker(symbol, exchange)
        try:
            bs, inc, cf, info = _call(lambda: (t.balance_sheet, t.income_stmt, t.cashflow, t.info or {}),
                                      f"statements for {symbol}")
        except TransientError:
            raise
        except Exception as e:  # network, delisted
            raise ProviderError(f"yfinance fetch failed for {symbol}: {e}") from e
        if inc is None or inc.empty or bs is None or bs.empty:
            raise ProviderError(f"No financial statements returned for {symbol} on {exchange}")

        annuals: list[AnnualFinancials] = []
        dropped: list[str] = []
        for col in sorted(set(inc.columns) | set(bs.columns), reverse=True):
            a = AnnualFinancials(
                period_end=col.date(),
                revenue=_pick(inc, col, "Total Revenue", "Operating Revenue"),
                gross_profit=_pick(inc, col, "Gross Profit"),
                operating_income=_pick(inc, col, "Operating Income"),
                ebit=_pick(inc, col, "EBIT"),
                interest_expense=_abs(_pick(inc, col, "Interest Expense", "Interest Expense Non Operating")),
                pretax_income=_pick(inc, col, "Pretax Income"),
                tax_provision=_pick(inc, col, "Tax Provision"),
                net_income=_pick(inc, col, "Net Income Common Stockholders", "Net Income",
                                 "Net Income From Continuing Operation Net Minority Interest"),
                depreciation=_abs(_pick(cf, col, "Depreciation And Amortization", "Depreciation")
                                  or _pick(inc, col, "Reconciled Depreciation",
                                           "Depreciation And Amortization In Income Statement")),
                total_assets=_pick(bs, col, "Total Assets"),
                total_liabilities=_pick(bs, col, "Total Liabilities Net Minority Interest"),
                current_assets=_pick(bs, col, "Current Assets"),
                current_liabilities=_pick(bs, col, "Current Liabilities"),
                common_equity=_pick(bs, col, "Common Stock Equity", "Stockholders Equity"),
                minority_interest=_pick(bs, col, "Minority Interest"),
                preferred_equity=_pick(bs, col, "Preferred Stock Equity", "Preferred Securities Outside Stock Equity"),
                total_debt=_pick(bs, col, "Total Debt"),
                cash_and_investments=_pick(bs, col, "Cash Cash Equivalents And Short Term Investments",
                                           "Cash And Cash Equivalents"),
                net_ppe=_pick(bs, col, "Net PPE"),
                goodwill_intangibles=_pick(bs, col, "Goodwill And Other Intangible Assets"),
                shares_outstanding=_pick(bs, col, "Ordinary Shares Number", "Share Issued"),
                operating_cash_flow=_pick(cf, col, "Operating Cash Flow"),
                capex=_abs(_pick(cf, col, "Capital Expenditure", "Purchase Of PPE")),
                change_in_working_capital=_pick(cf, col, "Change In Working Capital"),
                dividends_paid=_abs(_pick(cf, col, "Cash Dividends Paid")),
            )
            norm = _pick(inc, col, "Normalized Income")
            if norm is not None and a.net_income is not None:
                a.unusual_items = a.net_income - norm
            # Yahoo often returns a near-empty oldest column; drop years without core facts.
            if a.net_income is None or a.total_assets is None:
                dropped.append(str(a.period_end))
                continue
            annuals.append(a)

        notes = ["Yahoo Finance data: statement basis assumed consolidated; no filing dates or restatement history."]
        if dropped:
            notes.append(f"Dropped years without net income or total assets: {', '.join(dropped)}")
        fin_ccy = (info.get("financialCurrency") or "INR").upper()
        px_ccy = (info.get("currency") or "INR").upper()
        if fin_ccy != px_ccy and annuals:
            rates = self._fx_rates(fin_ccy, px_ccy, [a.period_end for a in annuals])
            for a in annuals:
                _scale_money(a, rates[a.period_end])
            notes.append(f"Statements reported in {fin_ccy}; converted to {px_ccy} at each fiscal year-end rate "
                         f"({', '.join(f'{d.year}: {r:.2f}' for d, r in rates.items())}).")
            fin_ccy = px_ccy
        return CompanyFundamentals(
            symbol=symbol.upper(), exchange=exchange.upper(),
            name=info.get("longName") or info.get("shortName") or symbol.upper(),
            sector=info.get("sector"), industry=info.get("industry"),
            currency=fin_ccy,
            annuals=annuals, source="yfinance", basis="consolidated (provider default, unverified)",
            fetched_at=datetime.now(timezone.utc),
            shares_outstanding_latest=_num(info.get("sharesOutstanding")), reported_bvps=_num(info.get("bookValue")),
            notes=notes,
        )

    def _fx_rates(self, src: str, dst: str, dates) -> dict:
        import yfinance as yf
        try:
            hist = yf.Ticker(f"{src}{dst}=X").history(start=min(dates).replace(month=1, day=1).isoformat(), interval="1d")
        except Exception as e:
            raise ProviderError(f"FX history {src}->{dst} failed: {e}") from e
        if hist is None or hist.empty:
            raise ProviderError(f"No FX history for {src}->{dst}")
        closes = hist["Close"].dropna()
        idx_dates = [ts.date() for ts in closes.index]
        out = {}
        for d in dates:
            prior = [i for i, x in enumerate(idx_dates) if x <= d]
            if not prior:
                raise ProviderError(f"No {src}{dst} rate on/before {d}")
            out[d] = float(closes.iloc[prior[-1]])
        return out

    _prefetched: dict = {}

    def prefetch(self, symbols: list[str], exchange: str = "NSE", chunk: int = 100) -> int:
        """Bulk closes: one Yahoo request per 100 symbols instead of one per symbol (~2,100 -> ~21 requests)."""
        import yfinance as yf
        got = 0
        tick = {_yahoo_symbol(s, exchange): s.upper() for s in symbols}
        names = list(tick)
        for i in range(0, len(names), chunk):
            part = names[i:i + chunk]
            try:
                df = _call(lambda: yf.download(part, period="7d", interval="1d", group_by="ticker", auto_adjust=False,
                                               threads=False, progress=False), f"bulk prices {i}")
            except Exception:
                continue  # fall back to per-symbol fetch for this chunk
            for ys in part:
                try:
                    closes = (df[ys] if len(part) > 1 else df)["Close"].dropna()
                except (KeyError, TypeError):
                    continue
                if len(closes):
                    YFinanceProvider._prefetched[(tick[ys], exchange.upper())] = (float(closes.iloc[-1]),
                                                                                  closes.index[-1].to_pydatetime())
                    got += 1
        return got

    def get_price(self, symbol: str, exchange: str = "NSE") -> PriceQuote:
        hit = YFinanceProvider._prefetched.get((symbol.upper(), exchange.upper()))
        if hit:
            return PriceQuote(price=hit[0], as_of=hit[1], source="yfinance (delayed close)", currency="INR")
        t = self._ticker(symbol, exchange)
        try:
            hist = _call(lambda: t.history(period="7d", interval="1d", auto_adjust=False), f"price for {symbol}")
        except TransientError:
            raise
        except Exception as e:
            raise ProviderError(f"yfinance price fetch failed for {symbol}: {e}") from e
        if hist is None or hist.empty:
            raise ProviderError(f"No price history for {symbol}")
        hist = hist.dropna(subset=["Close"])
        ts = hist.index[-1].to_pydatetime()
        currency, shares = "INR", None
        try:
            currency = t.fast_info.get("currency") or "INR"
            shares = _num(t.fast_info.get("shares"))
        except Exception:
            pass
        return PriceQuote(price=float(hist["Close"].iloc[-1]), as_of=ts, source="yfinance (delayed close)",
                          currency=currency, shares_outstanding=shares)
