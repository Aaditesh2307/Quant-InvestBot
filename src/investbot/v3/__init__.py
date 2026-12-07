"""Model v3 (design: "Invest bot model v3 design", 7 Dec 2026): five principles applied to every company in order.

  1. checks    validate the data with accounting identities -> data-quality score -> confidence
  2. classify  route each business type (lender, financial, cyclical, young, holding, operating) to its method
  3. growth    the growth the price implies, judged against a growth range from history and base rates
  4. value     value-driver formula: growth costs reinvestment; cash and debt added separately
  5. rules     an ordered rulebook; the first rule that fires sets the rating, and is shown

Thresholds live in config/rating_rules.toml, industry routing in config/industry_types.toml, hand corrections in
config/type_overrides.toml. Golden cases (tests/golden) pin the behaviour on companies that exposed bugs."""
