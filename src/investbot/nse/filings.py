"""Parse the CSVs that NSE's results pages export:
  * 'Corporate Filings > Financial Results' (up to the Dec-2024 quarter): PERIOD ENDED, RELATING TO, ** XBRL ...
  * 'Integrated Filing > Financials' (from early 2025): SYMBOL, QUARTER END DATE, CONSOLIDATED / STANDALONE, XBRL,
    TYPE OF SUBMISSION (Original / Revision) ... XBRL files named INTEGRATED_FILING_<FORMAT>_..., same taxonomy."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class FilingRow:
    company_name: str
    audited: bool
    consolidated: bool
    accounting: str          # Ind-AS New / NBFC-IND / Non-Ind-AS
    period: str              # Quarterly / Half-Yearly / Annual / ...
    period_ended: str        # ISO date
    relating_to: str
    xbrl_url: str | None     # None when NSE lists '-'
    fmt: str                 # INDAS / NBFC / BANKING / NONINDAS / UNKNOWN (from the XBRL file name)
    received: str | None
    disseminated: str | None


def _dt(s: str, fmt: str) -> str | None:
    s = (s or "").strip()
    if not s or s == "-":
        return None
    try:
        return datetime.strptime(s, fmt).isoformat()
    except ValueError:
        return None


def parse_listing_csv(path: str | Path) -> list[FilingRow]:
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
            url = r.get("** XBRL") or r.get("XBRL") or ""
            name = url.rsplit("/", 1)[-1]
            has_file = url.lower().endswith(".xml")
            stem = name.upper()
            for pre in ("INTEGRATED_FILING_", "IF_"):
                if stem.startswith(pre):
                    stem = stem[len(pre):]
            fmt = stem.split("_", 1)[0] if has_file else "UNKNOWN"
            fmt = {"LI": "INSURANCE", "GI": "INSURANCE", "INS": "INSURANCE"}.get(fmt, fmt)
            integrated = "QUARTER END DATE" in r
            pe = (_dt(r.get("PERIOD ENDED") or r.get("QUARTER END DATE", ""), "%d-%b-%Y") or "")[:10]
            cons = r.get("CONSOLIDATED / NON-CONSOLIDATED") or r.get("CONSOLIDATED / STANDALONE", "")
            relating = r.get("RELATING TO", "")
            if integrated and pe:
                relating = {"06": "First Quarter", "09": "Second Quarter", "12": "Third Quarter", "03": "Fourth Quarter"}.get(pe[5:7], "")
            dis = r.get("Exchange Dissemination Time") or r.get("EXCHANGE DISSEMINATION TIME", "")
            rec = r.get("Exchange Received Time") or r.get("BROADCAST DATE/TIME") or ""
            rows.append(FilingRow(
                company_name=r.get("COMPANY NAME", ""),
                audited=r.get("AUDITED / UNAUDITED", "").lower().startswith("audited"),
                consolidated=cons.lower() == "consolidated",
                accounting=r.get("IND AS/ NON IND AS", "") or fmt,
                period=r.get("PERIOD", "") or ("Quarterly" if integrated else ""),
                period_ended=pe,
                relating_to=relating,
                xbrl_url=url if has_file else None,
                fmt=fmt,
                received=_dt(rec, "%d-%b-%Y %H:%M:%S"),
                disseminated=_dt(dis, "%d-%b-%Y %H:%M:%S"),
            ))
    return rows
