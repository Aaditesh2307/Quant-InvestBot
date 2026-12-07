"""Builds small synthetic NSE-style XBRL instances that reproduce quirks seen in real filings."""

HEAD = ('<?xml version="1.0" encoding="UTF-8"?><xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:in-bse-fin="http://www.bseindia.com/xbrl/fin/2020-03-31/in-bse-fin" '
        'xmlns:xbrldi="http://xbrl.org/2006/xbrldi">')


def ctx(cid, sym, start=None, end=None, instant=None, dim=False):
    per = (f"<xbrli:instant>{instant}</xbrli:instant>" if instant else
           f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>")
    scen = ('<xbrli:scenario><xbrldi:explicitMember dimension="in-bse-fin:X">in-bse-fin:Y</xbrldi:explicitMember>'
            '</xbrli:scenario>') if dim else ""
    return (f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier scheme="http://www.nseindia.com/NSESymbol">'
            f'{sym}</xbrli:identifier></xbrli:entity><xbrli:period>{per}</xbrli:period>{scen}</xbrli:context>')


def fact(el, cid, value, unit="INR"):
    u = f' unitRef="{unit}" decimals="-5"' if unit else ""
    return f"<in-bse-fin:{el} contextRef=\"{cid}\"{u}>{value}</in-bse-fin:{el}>"


def annual_filing(sym="TESTCO", fy_end="2025-03-31", fy_start="2024-04-01", scale=1.0, owners_zero=False):
    """Annual consolidated results: quarter context + full-year context whose xbrli dates are WRONG
    (quarter dates) but whose reported-period facts say the full year - as in the real Schaeffler file."""
    q_start = fy_end[:4] + "-01-01"
    c = [ctx("OneD", sym, q_start, fy_end), ctx("FourD", sym, q_start, fy_end), ctx("OneI", sym, instant=fy_end),
         ctx("FourSeg", sym, q_start, fy_end, dim=True)]
    m = lambda x: f"{x * scale:.2f}"
    f = [fact("Symbol", "OneD", sym, None), fact("NameOfTheCompany", "OneD", "Test Co Limited", None),
         fact("DateOfStartOfReportingPeriod", "OneD", q_start, None), fact("DateOfEndOfReportingPeriod", "OneD", fy_end, None),
         fact("DateOfStartOfReportingPeriod", "FourD", fy_start, None), fact("DateOfEndOfReportingPeriod", "FourD", fy_end, None),
         fact("RevenueFromOperations", "OneD", m(250e7)), fact("RevenueFromOperations", "FourD", m(1000e7)),
         fact("RevenueFromOperations", "FourSeg", m(999e7)),          # dimensional: must be ignored
         fact("OtherIncome", "FourD", m(20e7)), fact("FinanceCosts", "FourD", m(5e7)),
         fact("DepreciationDepletionAndAmortisationExpense", "FourD", m(30e7)),
         fact("ProfitBeforeExceptionalItemsAndTax", "FourD", m(200e7)), fact("ExceptionalItemsBeforeTax", "FourD", m(-20e7)),
         fact("ProfitBeforeTax", "FourD", m(180e7)), fact("TaxExpense", "FourD", m(45e7)),
         fact("ProfitLossForPeriod", "FourD", m(135e7)),
         fact("ProfitOrLossAttributableToOwnersOfParent", "FourD", "0.00" if owners_zero else m(130e7)),
         fact("ProfitOrLossAttributableToNonControllingInterests", "FourD", m(5e7)),
         fact("PaidUpValueOfEquityShareCapital", "FourD", "200000000.00"), fact("FaceValueOfEquityShareCapital", "FourD", "2", "INRPerShare"),
         fact("CashFlowsFromUsedInOperatingActivities", "FourD", m(150e7)),
         fact("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "FourD", m(40e7)),
         fact("PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities", "FourD", m(10e7)),
         fact("DividendsPaidClassifiedAsFinancingActivities", "FourD", m(50e7)),
         fact("AdjustmentsForDecreaseIncreaseInInventories", "FourD", m(-8e7)),
         fact("AdjustmentsForDecreaseIncreaseInTradeReceivablesCurrent", "FourD", m(-6e7)),
         fact("AdjustmentsForIncreaseDecreaseInTradePayablesCurrent", "FourD", m(4e7)),
         fact("Assets", "OneI", m(1000e7)), fact("Liabilities", "OneI", m(400e7)), fact("Equity", "OneI", m(600e7)),
         fact("EquityAttributableToOwnersOfParent", "OneI", m(580e7)), fact("NonControllingInterest", "OneI", m(20e7)),
         fact("CurrentAssets", "OneI", m(500e7)), fact("CurrentLiabilities", "OneI", m(250e7)),
         fact("CashAndCashEquivalents", "OneI", m(60e7)), fact("BankBalanceOtherThanCashAndCashEquivalents", "OneI", m(30e7)),
         fact("CurrentInvestments", "OneI", m(10e7)), fact("PropertyPlantAndEquipment", "OneI", m(300e7)),
         fact("Goodwill", "OneI", m(5e7)), fact("OtherIntangibleAssets", "OneI", m(15e7)),
         fact("BorrowingsNoncurrent", "OneI", m(60e7)), fact("BorrowingsCurrent", "OneI", m(40e7))]
    return (HEAD + "".join(c) + "".join(f) + "</xbrli:xbrl>").encode()


LISTING_HEADER = ('"COMPANY NAME","AUDITED / UNAUDITED","CUMULATIVE / NON-CUMULATIVE","CONSOLIDATED / NON-CONSOLIDATED",'
                  '"IND AS/ NON IND AS","PERIOD","PERIOD ENDED","RELATING TO","** XBRL","Exchange Received Time",'
                  '"Exchange Dissemination Time","Time Taken"\n')


def listing_row(url, period_ended="31-Mar-2025", consolidated=True, disseminated="20-May-2025 18:00:00"):
    return (f'"Test Co Limited","Audited","Non-cumulative","{"Consolidated" if consolidated else "Non-Consolidated"}",'
            f'"Ind-AS New","Annual","{period_ended}","Annual","{url}","{disseminated}","{disseminated}","00:00:30"\n')
