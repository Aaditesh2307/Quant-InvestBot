"""XBRL element -> bot field, per filing format. First candidate present wins; 'sum' fields add all present.

VERIFIED = element names seen in real NSE filings: Asian Paints & HDFC Bank (Q3 FY25 consolidated) for the
P&L, Schaeffler India (FY2024 annual consolidated) for the balance sheet and cash flow, re-confirmed on
Asian Hotels (West) FY21, Eros FY24, IL&FS Transportation FY19; bank P&L also on SBI and PNB (Q3 FY25).
Everything else is the expected in-bse-fin / Ind AS taxonomy name and is UNVERIFIED until checked against
an annual (March) filing with `investbot xbrl-inspect <file>`. An unverified name that is wrong simply
yields a missing field -> the data-quality gate reports it -> NO SIGNAL, never a wrong number."""
from __future__ import annotations

# field: (candidates, verified)
INDAS_DURATION = {
    "revenue": (["RevenueFromOperations"], True),
    "other_income": (["OtherIncome"], True),
    "depreciation": (["DepreciationDepletionAndAmortisationExpense"], True),
    "interest_expense": (["FinanceCosts"], True),
    "pbt_before_exceptional": (["ProfitBeforeExceptionalItemsAndTax"], True),
    "exceptional": (["ExceptionalItemsBeforeTax"], True),
    "pretax_income": (["ProfitBeforeTax"], True),
    "tax_provision": (["TaxExpense"], True),
    "net_income_parent": (["ProfitOrLossAttributableToOwnersOfParent"], True),
    "net_income_total": (["ProfitLossForPeriod"], True),
    "net_income_minority": (["ProfitOrLossAttributableToNonControllingInterests"], True),
    "diluted_eps": (["DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations"], True),
    "basic_eps": (["BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations"], True),
    "paid_up_capital": (["PaidUpValueOfEquityShareCapital"], True),
    "face_value": (["FaceValueOfEquityShareCapital"], True),
    # cash flow (filed with half-year / annual results)
    "operating_cash_flow": (["CashFlowsFromUsedInOperatingActivities"], True),
    "capex": (["PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
               "PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",
               "PurchaseOfIntangibleAssetsUnderDevelopment"], True),  # summed
    "dividends_paid": (["DividendsPaidClassifiedAsFinancingActivities"], True),
    # Ind AS 116: lease cost sits in depreciation (added back) + financing cash flow. Owner earnings must deduct
    # the lease payments, or asset-light companies look far richer (verified Accelya FY26: Rs 36 cr).
    "lease_payments": (["PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities"], True),
}
INDAS_INSTANT = {  # statement of assets & liabilities
    "total_assets": (["Assets"], True),
    "total_liabilities": (["Liabilities"], True),
    "common_equity_parent": (["EquityAttributableToOwnersOfParent"], True),
    "total_equity": (["Equity"], True),
    "minority_interest": (["NonControllingInterest"], True),
    "current_assets": (["CurrentAssets"], True),
    "current_liabilities": (["CurrentLiabilities"], True),
    "cash_and_investments": (["CashAndCashEquivalents", "BankBalanceOtherThanCashAndCashEquivalents",
                              "CurrentInvestments"], True),  # summed
    "net_ppe": (["PropertyPlantAndEquipment"], True),
    "goodwill_intangibles": (["Goodwill", "OtherIntangibleAssets"], True),  # summed
    "total_debt": (["BorrowingsNoncurrent", "BorrowingsCurrent"], True),  # summed
}
SUM_FIELDS = {"goodwill_intangibles", "total_debt", "capex", "cash_and_investments"}

# Working-capital change = sum of the cash-flow statement's working-capital adjustment lines (cash-effect sign).
# Verified on Schaeffler FY2024: inventories, receivables, payables, other current liabilities lines.
PATTERN_FIELDS = {"change_in_working_capital": r"^AdjustmentsFor(DecreaseIncrease|IncreaseDecrease)In"}

BANKING_DURATION = {
    "revenue": (["Income"], True),
    "other_income": (["OtherIncome"], True),
    "interest_expense": (["InterestExpended"], True),
    "provisions": (["ProvisionsOtherThanTaxAndContingencies"], True),
    "exceptional": (["ExceptionalItems"], True),
    "pretax_income": (["ProfitLossFromOrdinaryActivitiesBeforeTax"], True),
    "tax_provision": (["TaxExpense"], True),
    "net_income_parent": (["ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates"], True),
    "net_income_total": (["ProfitLossForThePeriod"], True),
    "diluted_eps": (["DilutedEarningsPerShareAfterExtraordinaryItems"], True),
    "basic_eps": (["BasicEarningsPerShareAfterExtraordinaryItems"], True),
    "paid_up_capital": (["PaidUpValueOfEquityShareCapital"], True),
    "face_value": (["FaceValueOfEquityShareCapital"], True),
}
BANKING_INSTANT = {  # UNVERIFIED (bank balance-sheet format: Capital + Reserves, Deposits, Advances)
    "total_assets": (["Assets", "TotalAssets"], False),
    "capital": (["Capital"], False),
    "reserves": (["ReservesAndSurplus"], False),
    "minority_interest": (["MinorityInterest"], False),
    "total_debt": (["Borrowings"], False),
}

# NBFC-IND results use the Ind AS Division III layout. P&L names verified identical to Ind AS on Geojit and
# Health X Platform (Q3 FY25); NBFC cash-flow and balance-sheet names not yet seen in an annual filing.
_CF = {"operating_cash_flow", "capex", "dividends_paid"}
NBFC_DURATION = {k: (v[0], v[1] and k not in _CF) for k, v in INDAS_DURATION.items()}
NBFC_INSTANT = {k: (v[0], False) for k, v in INDAS_INSTANT.items()}

MAPS = {
    "INDAS": (INDAS_DURATION, INDAS_INSTANT),
    "NONINDAS": ({k: (v[0], False) for k, v in INDAS_DURATION.items()}, {k: (v[0], False) for k, v in INDAS_INSTANT.items()}),
    "NBFC": (NBFC_DURATION, NBFC_INSTANT),
    "BANKING": (BANKING_DURATION, BANKING_INSTANT),
}
FINANCIAL_FORMATS = {"BANKING", "NBFC"}
