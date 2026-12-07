from __future__ import annotations

from statistics import mean, pstdev
from typing import Iterable


def div(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


def clean(xs: Iterable[float | None]) -> list[float]:
    return [x for x in xs if x is not None]


def avg(xs: Iterable[float | None]) -> float | None:
    c = clean(xs)
    return mean(c) if c else None


def cv(xs: Iterable[float | None]) -> float | None:
    """Coefficient of variation (stdev / |mean|)."""
    c = clean(xs)
    if len(c) < 2 or mean(c) == 0:
        return None
    return pstdev(c) / abs(mean(c))


def cagr(newest: float | None, oldest: float | None, years: float) -> float | None:
    if newest is None or oldest is None or years <= 0 or newest <= 0 or oldest <= 0:
        return None
    return (newest / oldest) ** (1 / years) - 1


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))
