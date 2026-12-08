# investbot — Buffett-style fundamental analysis for NSE/BSE

Manually triggered research tool: pulls company financials + current price, computes book value,
owner earnings and a bear/base/bull intrinsic value, scores business quality, and issues
**BUY / HOLD / SELL / AVOID / NO SIGNAL** with a **target, buy-below and sell-above price**.
Every run is saved (SQLite) and written as an HTML + Markdown report with all assumptions.

Scope: phase 1 (investment analysis) only. Satellite/oil-storage CV and HFT are separate future systems.
No orders are placed.

## Setup

```bash
uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"
# optional broker price feeds
uv pip install --python .venv/bin/python -e ".[groww]"   # or .[kite]
cp .env.example .env   # only needed for Groww/Kite
```

## Daily use: just run `investbot`

```bash
.venv/bin/investbot          # interactive menu: import CSVs, rate all / some / watchlist, coverage, history, reports
```

Every menu option is also a scriptable command (`analyze`, `watchlist`, `nse-ingest`, `nse-coverage`,
`history`, `xbrl-inspect`; see `investbot -h`). Reports land in `reports/<date>/<SYMBOL>.html` plus
`SUMMARY.html` (rating table with a "Why" column for every company, including NO SIGNAL).

**Dashboard (menu D, or `investbot dashboard --open`).** `reports/dashboard.html`: every company in the
database with its trend, rating, valuation (undervalued / fair / overvalued, price vs fair value bar) and key
signals. Click a tile segment to filter (e.g. *improving* + *undervalued*); search, type, minimum revenue,
"core profit positive", "has balance sheet", sorting, CSV export of the filtered list; click a row for the
full period-by-period detail (with the Buffett checklist, pass/fail per check, and what the rating means).

**Live tracking.** The page is three files: `dashboard.html`, `dashboard-data.js` (all company data) and
`dashboard-live.js` (a tiny status file). Imports and rating runs update the status every 2 s and rebuild the data
every 5 min; the page polls the status (toolbar: *Auto-refresh* on/off switch, interval 5 s – 5 min, *Refresh
now*, light/dark) and shows a progress card (done / total, errors, rate, ETA). When the data changes it updates
**in place**: filters, scroll and the open detail panel are kept, changed rows flash, and a *Changes since you
opened* feed lists rating / trend / valuation changes. For a job that does not report progress itself, run
`investbot dashboard --watch` (status from the database every 5 s).

**Full vs provisional ratings.** 3+ years of annual statements → full rating (growth DCF, all checks).
1–2 years → **provisional** rating on earnings-power value (zero growth). A provisional rating can say
BUY (cheap even with no growth) but never SELL on price, since zero growth cannot prove a growing company is
too expensive; it says HOLD + OVERVALUED and shows the growth the price implies (reverse DCF).

**Trends (menu T, or `investbot trends [SYMBOL]`).** Uses *every* imported filing, quarterly included:
latest quarter vs the same quarter last year (or, with only one period loaded, vs the average of the earlier
quarters of the same year), operating margin change, and balance-sheet direction (assets vs liabilities,
equity, debt) across every balance-sheet date loaded. Verdict per company: IMPROVING / STABLE / MIXED /
DETERIORATING. Output: `reports/<date>/TRENDS.html` + `trends.csv` (opens in Excel); one symbol gives a
detailed period-by-period view. What each filing carries (verified): Jun/Dec quarterly filings = P&L only;
Sep half-year and Mar annual filings = P&L + balance sheet + cash flow.

## Data: NSE only (no Yahoo by default)

* **Financials:** the XBRL filings listed in the NSE results CSVs you import (`--fundamentals nse`, default).
* **Prices:** NSE's daily bhavcopy `sec_bhavdata_full_DDMMYYYY.csv`, one file with every listed security's close
  (`--price-source nse`, default). Downloaded once per trading day from NSE's archive into `data/bhavcopy/`, or
  drop the file in the project folder yourself.
* **Speed:** everything is local, so `investbot rate-all` re-rates ~2,100 companies in ~5 seconds.
* **Daily routine (menu U, `investbot daily`):** drop the day's results CSV in the project folder / `data/inbox/`.
  Only CSVs not seen before are read (tracked by content hash), only filings not already in the database are
  downloaded, only the companies with new filings are re-rated, and already-valued companies get today's price.
  Then the dashboard is rebuilt and rating changes are listed.
* Yahoo (`yfinance`, `auto`) still exists as an explicit opt-in for experiments; nothing uses it by default and the
  dashboard ignores Yahoo-based ratings.

Model 2.0 (valuation): risk-tiered cost of equity (11% quality / 12% default / 13.5% risky; cyclical sectors never
get the quality tier), 6% terminal growth, growth = median of revenue CAGR, EPS CAGR and ROE×retention, a 10+10-year
horizon for durable high-ROE businesses, cash-flow base = owner earnings before working-capital swings, and SELL only
when overvalued AND weakening (quality or trend); otherwise "HOLD (expensive)". `investbot calibrate` rates the
Nifty 50 and warns if the distribution is lopsided.

## Official NSE data (recommended fundamentals source)

NSE has no public API for results, but its *Corporate Filings → Financial Results* page exports a CSV
listing every filing with a link to its XBRL file (machine-readable, full rupees, filed by the company).

```bash
# 1. On nseindia.com > Corporate Filings > Financial Results, export the CSV for the periods you need.
#    For valuation you need ANNUAL results (year-end March, plus Dec-year-end companies) for 5-10 years;
#    those carry the balance sheet and cash flow. Quarterly files only carry the P&L.
# 2. Load them (re-runnable: already-downloaded files are reused, failed ones retried):
.venv/bin/investbot nse-ingest ~/Downloads/CF-FR-*.csv
# 3. See what was found per year, then analyze:
.venv/bin/investbot nse-coverage TCS
.venv/bin/investbot analyze TCS --fundamentals nse
.venv/bin/investbot xbrl-inspect data/xbrl/<file>.xml     # every fact in one filing (mapping work)
```

NSE's archive silently drops downloads from clients that identify as bots; see `NSE_USER_AGENT`
in `.env.example` and decide whether to set it. Quirks handled (each verified on a real filing):
context dates that contradict the reported period (the reported-period facts win), owners'-profit
lines filed as 0.00 (repaired from total − minority and noted), one basis (consolidated preferred)
for all years, restated values (latest wins, difference noted), dimensional/segment rows excluded,
format from the file name (`BANKING`/`NBFC` → bank model). Bank and NBFC balance-sheet mappings are
not verified yet; `nse-coverage` lists unverified fields for each company.

## The method

| Step | What | Why |
|---|---|---|
| Book value | `(Total assets − Total liabilities) ÷ shares`, then minus minority interest & preference capital; tangible BV and Graham NCAV too | Your formula, made correct. It is a floor, not intrinsic value: TCS trades at ~9× book because it earns 50% ROE on it. |
| Owner earnings | `Net income − one-offs + D&A + ΔWC − maintenance capex` (Buffett 1986) | The cash a business can actually hand owners. |
| Maintenance capex | Greenwald: growth capex = (PP&E/Sales) × ΔSales; maintenance = capex − growth capex, floored at D&A | Not reported anywhere; this is the standard estimate. |
| Intrinsic value | 2-stage DCF of per-share owner earnings at cost of equity (12%): 5 yrs at base growth, 5 yrs fading to 5% terminal | Equity cash flow ⇒ cost of equity, no net-debt bridge (no double count). |
| Growth | lower of historical revenue / EPS CAGR, capped at 15% | Conservative; sustainable growth (ROE × retention) shown as a sanity flag. |
| Bear / bull | bear: ½ growth, r+1%, lower OE start; bull: +3% growth, r−1% | Range instead of false precision; 5×5 sensitivity grid in report. |
| Reverse DCF | growth the current price already implies | Most useful single number: "the market expects 24%/yr from HUL; history says 2%". |
| Banks/NBFCs/insurers | justified P/B = (ROE − g)/(r − g) | Owner earnings/capex are meaningless for lenders. |
| Quality | 12-point Buffett checklist (ROE, ROCE, D/E, interest cover, FCF conversion, margin stability, growth > inflation, dilution, no loss years) + Piotroski F-score | BUY requires ≥60% and no critical failure. |
| Data gate | <3 years, stale statements (>15 mo), stale price (>4 days), missing fields, currency mismatch, vendor contradicting itself >30% ⇒ **NO SIGNAL** | Bad data must never produce a confident call. |

**Signals:** BUY = price ≤ fair × (1 − 30% MoS) and quality passes ·
HOLD = between buy-below and sell-above · SELL = price ≥ max(bull value, fair × 1.3) or quality broken ·
AVOID = cheap but fails quality (value trap) · Target = base-case fair value.
All thresholds are in `config/settings.toml` and are stored with each run.

## Changes vs. the ChatGPT plan

Kept: provider abstraction, book value ≠ intrinsic value, owner-earnings DCF with ranges, data-quality
gating, auditable reports, no order routing, HFT/satellite kept separate.

Changed / added:
- **Concrete numbers.** The doc left discount rate, terminal growth, margin of safety and maintenance-capex
  method open. Defaults here: 12% / 5% / 30% / Greenwald, all configurable.
- **Real BUY/SELL/TARGET.** The doc diluted your ask into "BUY CANDIDATE / REVIEW". You get explicit BUY/SELL
  plus buy-below / target / sell-above prices; AVOID separates value traps from SELLs.
- **Fundamentals source.** The doc pointed at parsing NSE filings by hand, which is weeks of XBRL work.
  MVP uses Yahoo Finance (free, 4–5 years, consolidated) behind an adapter, plus `--fundamentals manual`
  JSON files for figures you've reconciled against annual reports. Groww/Kite supply *prices only*:
  neither API provides financial statements.
- **SQLite + CLI instead of PostgreSQL + Streamlit.** Single-user manual tool; zero ops.
- **Banks not excluded.** Justified P/B model instead of NO SIGNAL (low confidence, flagged).
- **Added:** reverse DCF, one-off item stripping, USD→INR conversion (Infosys reports in USD on Yahoo),
  Graham number, earnings-power value, Piotroski F-score, vendor self-consistency check, share-count jump
  detection (mergers/bonus issues), new-filing detection.

## Groww vs Zerodha for later HFT

For this phase price latency is irrelevant; the daily close is enough, so yfinance is the default and Groww
is wired in as an option. For the future HFT phase **neither** is a microsecond feed. Both are retail
REST/WebSocket APIs with ~1s-scale snapshots and rate limits. Kite Connect is the more mature choice for
retail algo work (larger WebSocket capacity, longer track record, bigger community). True tick-by-tick /
low-latency data means NSE's co-location / TBT feeds through an exchange member, which is a separate
procurement and system. See the ChatGPT doc §3 and re-check SEBI's retail-algo rules before automating orders.

## Trend lists: what is ranked and why (review fixes, Dec 2026)

`investbot trends` (and the dashboard and `investbot trends-pdf`) now screen every company before ranking it:

- **One company, one row.** Renamed companies are merged using NSE's symbol-change list and the BSE scrip code
  in every filing (e.g. AMIORG → ACUTAAS, WELSPUNIND → WELSPUNLIV). Merged or delisted companies (HDFC, IWEL) are
  marked **NOT TRADED**.
- **Tradable and liquid.** A company must have traded in the last 30 days, with market cap ≥ ₹500 cr and
  ≥ ₹1 cr traded a day, or it is marked **SMALL / ILLIQUID**. The limits are under `[screen]` in
  `config/settings.toml`. Prices come from NSE's daily closing-price files (bhavcopies).
- **Not scored:** negative or near-zero revenue (investment companies, shells) is marked **EXCLUDED**. A move
  above ±500% or a likely acquisition (assets +50%) is marked **NEEDS REVIEW**.
- **Fixed numbers:**
  - Filings off by a power of ten (a lakhs/crores mix-up, e.g. PFC Dec-2023, SRF Mar-2023) are repaired.
  - Lenders are judged on pre-tax margin, not EBIT margin.
  - Small bases are not turned into percentages.
  - Balance sheets more than about two quarters older than the latest results are ignored.
  - A half-year or annual figure that contradicts its own quarters is flagged.
- **Weighted score:**
  - Weights: core profit ±2, cash conversion (operating cash flow ÷ profit) ±1.5; revenue, margin and
    assets vs liabilities ±1; smaller balance-sheet moves ±0.5; red flags −3.
  - Shown alongside: Piotroski F-score, P/E (last four quarters), P/B, P/tangible book and EV/EBIT.
  - NSE's files carry no sector, so the multiples are not compared with peers.
- **Freshness gate.** If the newest results are more than a quarter behind what is already due, every output
  carries a STALE warning, and `trends-pdf` refuses to build without `--allow-stale`.
- **Evidence:**
  - `investbot backtest` scores every company point-in-time, using only filings published by each date, and
    measures the next 3 and 12 months' returns by score quintile against a Piotroski benchmark. Report:
    `reports/backtest/`.
  - Each `investbot trends` run records that day's investable calls. `investbot paper` shows how they have
    done since.

## Company pages

There is one company page, not a file per company: run `investbot dashboard --serve` and open
http://127.0.0.1:8765/company.html?s=TCS (or click "full report" in the dashboard). The server builds the report on
request from the latest rating and filings in the database (tabs: rating, trend, past ratings; type a symbol to
switch; old symbols open the renamed company). Rating runs write only `reports/<date>/SUMMARY.html`.

## Model 3.0 (v3 design, Dec 2026): how a rating is made

Ratings from NSE filings (`analyze`, `watchlist`, `rate-all`) use `src/investbot/v3/`. Every company passes five steps
in the same order; every threshold is in `config/rating_rules.toml` (changes are recorded there with the evidence).

1. **Data checks** (`v3/checks.py`): ten accounting identities (quarters add up to the year, balance sheet balances,
   EPS matches profit, declared units, unit sanity, restatements, derived quarters, freshness, signs and ranges,
   entity continuity) give a 0-100 score: 80+ high, 60-79 medium, below 60 low confidence. Each failure is logged in
   the `dq_failures` table. Comparisons against a year the company later restated are flagged, not scored (Coal India).
2. **Business type** (`v3/classify.py`, `config/industry_types.toml`, manual `config/type_overrides.toml`): lender
   (justified price/book), financial (value driver on ROE), cyclical (normalised margin), young (implied growth only),
   holding (not valued), operating (value driver on NOPAT). Each type has its own quality checklist.
3. **Growth range** (`v3/growth.py`): base rates of revenue growth by size and prior growth from all NSE companies,
   blended with the company's own record, at the 10th-90th percentiles; capped by what reinvestment can fund.
4. **Value driver** (`v3/value.py`): V = NOPAT x (1 - g / RONIC) / (r - g), growth fading to 5% by year 10.
   Values at each percentile give the value range; the growth the price implies is solved and stated in plain words.
5. **Rulebook** (`v3/rules.py`), first match wins: 1 not rated (data) · 2 not rated (untradable) · 3 not rated
   (fewer than 3 annual filings) · 4 Avoid (red flag) · 4b not rated (no method) · 5 Buy · 6 Expensive · 7 Watch · 8 Hold.

**Golden tests** (`tests/test_golden.py`): the companies that exposed past bugs, on frozen data
(`tests/golden/fixtures.json.gz`; refreeze on purpose only with `investbot golden-freeze`). When a rating looks wrong,
add the company with the expected output there first, then fix the general rule.

**Calibration** (`investbot backtest-v3`, report `reports/backtest/V3_BACKTEST.md`): every company re-rated at 13
past dates with only the data known then; rating groups vs the top-500 cap-weighted index after 0.75% costs; thresholds
chosen on the first 60% of dates and adopted only if they also win by 1 pp on the later dates. The 7 Dec 2026 run moved
Buy to the 10th-percentile value, Expensive to the 75th and the quality bar to 60%. Caveat: the XBRL history starts at
FY23, so nobody has 3 annual filings before mid-2025; the calibration counts earlier dates as if rule 3 did not apply.

## Valuation model 2.1 (Accelya review, Dec 2026)

Model 2.0 rated Accelya a BUY at ₹1,901 against a price of ₹947. Model 2.1 rates it HOLD, fairly valued, at ₹895.
What changed:

- **Growth from the record:**
  - base growth is the *lower* of revenue and EPS growth;
  - when EPS is shrinking it is 0–2%, with no assumed recovery;
  - the quality-company floor applies only when both revenue and EPS have actually grown;
  - terminal growth is never above the base growth (2.0 faded every company up to 6% forever).
- **Cash, not accounting profit:** lease payments are deducted from owner earnings, because their depreciation is
  added back. Intangible assets under development count as capex.
- **Growth ladder:** every report shows fair value at 0/2/4/6% growth.
- **A BUY must survive pessimistic inputs.** Otherwise it is capped at HOLD ("watch, not buy") when any of these
  hold:
  - the price is above the value at half the base growth;
  - confidence is low and the price is above the bear case;
  - both growth checks fail;
  - the dividend is being paid out of the balance sheet.
- **New quality checks:**
  - *operating-margin direction* (a steady decline, which the stability check missed);
  - *dividend sustainable*: payout above 100% while cash or equity shrink, and dividend cuts.
- **Trend fix:** a balance sheet where both assets and liabilities shrink is no longer scored as an improvement.
- **Sector:** industry for the ~750 Nifty Total Market companies (NSE's index list). Each company gets P/E, P/B
  and EV/EBIT against its sector median. Commodity and utility industries get no quality-tier growth floor.

## Daily data

`investbot daily`:

- Appends each trading day's NSE bhavcopy (the UDiFF format, keyed by ISIN) from 1 Oct 2026 onward.
- Re-rates valued companies at today's price; fundamentals stay fixed until a new filing arrives.
- Saves a dated snapshot of every rating (the paper-trading record).
- Alerts when a price crosses into the buy zone (≤ buy-below) or the sell zone (≥ sell-above), or a signal
  changes to BUY or SELL.

Prices are split/bonus adjusted through NSE's PREV_CLOSE. Alerts on red-flag *announcements* are not included:
they need NSE's internal announcements API, which this tool does not use.

## Known limitations (read before trusting a number)

- v3: the filings carry no comparison columns, so a restated prior year cannot be rebuilt; promoter pledges, order
  books and corporate announcements are not available (pledge is reported as "not checked"); holding companies are not
  valued. About 73% of rated companies come out Expensive with a 5% terminal growth and 11-13.5% discount rates.
- Yahoo provides ~4–5 years with no filing dates or restatements. Not point-in-time, so it is **not valid for
  backtesting**. Buffett would want 10 years; use manual JSON for that.
- Statement basis is assumed consolidated. Verify for holding companies.
- Bank model ignores NPA, capital adequacy and CASA. Yahoo's bank data is inconsistent (e.g. HDFC Bank → NO SIGNAL).
- Asset-light quality compounders (HUL, Asian Paints, Pidilite) will mostly show OVERVALUED. That is the
  honest Buffett answer at 12% cost of equity and 50–60× earnings. The reverse-DCF line shows what you'd
  have to believe to buy them.

## Layout

```
config/settings.toml        all model assumptions
config/watchlist.txt        symbols for `investbot watchlist`
data/manual/*.json          hand-reconciled fundamentals (EXAMPLE.json = template)
src/investbot/providers/    yfinance, manual, groww, kite adapters
src/investbot/analysis/     metrics, owner_earnings, valuation, quality, signals, engine (pure)
src/investbot/reports/      Markdown + HTML rendering
src/investbot/storage/      SQLite run history + statement cache
tests/                      21 tests: closed-form DCF, Greenwald capex, signal rules, determinism
```

Model-generated research for personal use, not investment advice.
