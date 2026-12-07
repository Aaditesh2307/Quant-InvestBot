"""Minimal, dependency-free XBRL instance parser for SEBI/NSE results filings (in-bse-fin taxonomy).

Period of each fact: the DateOfStart/EndOfReportingPeriod facts reported INSIDE that context win over the
context's own xbrli dates. Verified on Schaeffler India's FY2024 annual filing: context "FourD" carries
xbrli dates Oct-Dec 2024, but its reported period (and its revenue of Rs 8,232 cr) is Jan-Dec 2024.
Context ids ("OneD", "FourD") are filer-software conventions and are never interpreted."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass

XBRLI = "{http://www.xbrl.org/2003/instance}"


@dataclass
class Fact:
    element: str            # local name, e.g. RevenueFromOperations
    start: str | None       # duration start (ISO) or None for instants
    end: str                # duration end or instant date
    instant: bool
    value: float | None     # numeric value (already in full units, e.g. rupees)
    text: str | None        # non-numeric value
    unit: str | None
    decimals: str | None
    dimensional: bool       # context has an axis/member (segment rows, breakdowns)


@dataclass
class ParsedFiling:
    symbol: str | None
    company_name: str | None
    facts: list[Fact]

    def meta(self, element: str) -> str | None:
        for f in self.facts:
            if f.element == element and f.text:
                return f.text
        return None


def parse_xbrl(data: bytes) -> ParsedFiling:
    root = ET.fromstring(data)
    contexts = {}
    symbol = None
    for ctx in root.iter(f"{XBRLI}context"):
        cid = ctx.get("id")
        ident = ctx.find(f"{XBRLI}entity/{XBRLI}identifier")
        if ident is not None and ident.text and "NSESymbol" in (ident.get("scheme") or ""):
            symbol = symbol or ident.text.strip()
        per = ctx.find(f"{XBRLI}period")
        inst = per.find(f"{XBRLI}instant") if per is not None else None
        start = per.find(f"{XBRLI}startDate") if per is not None else None
        end = per.find(f"{XBRLI}endDate") if per is not None else None
        dimensional = ctx.find(f"{XBRLI}scenario") is not None or ctx.find(f"{XBRLI}entity/{XBRLI}segment") is not None
        if inst is not None:
            contexts[cid] = (None, inst.text.strip(), True, dimensional)
        elif start is not None and end is not None:
            contexts[cid] = (start.text.strip(), end.text.strip(), False, dimensional)

    reported: dict[str, dict[str, str]] = {}
    for el in root:
        local = el.tag.split("}", 1)[-1]
        if local in ("DateOfStartOfReportingPeriod", "DateOfEndOfReportingPeriod") and el.get("contextRef") and el.text:
            reported.setdefault(el.get("contextRef"), {})[local] = el.text.strip()[:10]
    for ref, rp in reported.items():
        if ref in contexts and not contexts[ref][2] and len(rp) == 2:
            s0, e0, inst0, dim0 = contexts[ref]
            contexts[ref] = (rp["DateOfStartOfReportingPeriod"], rp["DateOfEndOfReportingPeriod"], inst0, dim0)

    facts = []
    for el in root:
        ref = el.get("contextRef")
        if ref is None or ref not in contexts:
            continue
        local = el.tag.split("}", 1)[-1]
        start, end, instant, dim = contexts[ref]
        raw = (el.text or "").strip()
        num = None
        if el.get("unitRef") is not None:
            try:
                num = float(raw)
            except ValueError:
                num = None
        facts.append(Fact(local, start, end, instant, num, None if num is not None else raw,
                          el.get("unitRef"), el.get("decimals"), dim))
    pf = ParsedFiling(symbol=symbol, company_name=None, facts=facts)
    pf.symbol = pf.meta("Symbol") or symbol
    pf.company_name = pf.meta("NameOfTheCompany")
    return pf
