---
id: credit_and_snapshots
title: Credit decisions and snapshot facts
skills:
  - sql-quality
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/exposure_month.csv')
---

# Credit limits and snapshots

Add `warehouse/snapshots.py`.

## Facts

- `fact_credit_decision`: requested versus approved amount, decision type (`new`, `increase`, `reduce`, `cancel`), decision date, and reason. Look up buyer and policyholder surrogates as of the decision date.
- `fact_credit_exposure_month`: grain is month end, policyholder, and buyer. Columns include approved limit, utilized exposure, utilization percent, country, industry, risk grade, and `over_limit_flag`.
- A row with utilized exposure above the approved limit and a false flag is quarantined with rule `exposure_within_limit`. A flagged row is loaded.
- `fact_policy_exposure_month`: periodic snapshot, one row per policy per month, with written, earned, and paid amounts.
- `fact_claim_lifecycle`: accumulating snapshot, one row per claim, with reported time, first paid time, latest reserve, total paid, and open/closed status. CLM001 is closed, paid 1500, latest reserve 2500.
- `mart_loss_ratio`: incurred (paid plus latest reserve) divided by earned premium.

## Interface contract

Depends on staging, dimensions, and facts. Those modules are already in the workspace, including `warehouse/sqlutil.py`. Do not rewrite them. This spec adds `warehouse/snapshots.py`.

### warehouse/snapshots.py

- `build_snapshots(con, batch_id: str) -> dict[str, int]` — keys `decisions`, `exposure_loaded`, `exposure_rejected`.
- `load_credit_decisions(con, batch_id: str) -> int` — upsert `fact_credit_decision` by `decision_id`. Columns: `decision_id`, `buyer_id`, `buyer_sk`, `policyholder_id`, `policyholder_sk`, `requested_amount`, `approved_amount`, `decision_type`, `decision_date`, `reason`, `batch_id`. Surrogate keys are the versions effective on `decision_date`.
- `load_credit_exposure(con, batch_id: str) -> dict[str, int]` — keys `loaded` and `rejected`. Grain of `fact_credit_exposure_month` is `month_end`, `policyholder_id`, `buyer_id`. Columns include `approved_limit`, `utilized_amount`, `utilization_pct`, `over_limit_flag`, `country_code`, `industry`, `risk_grade`, `policy_id`, `currency_code`, `buyer_sk`, `policyholder_sk`, `batch_id`. Utilized above approved with a false flag is quarantined with rule id `exposure_within_limit` and `status` `open`. A true flag is loaded.
- `build_policy_exposure(con, batch_id: str) -> None` — `fact_policy_exposure_month` columns `month_end`, `policy_id`, `written_amount`, `earned_amount`, `paid_amount`, `batch_id`. `month_end` is the last day of the activity month.
- `build_claim_lifecycle(con, batch_id: str) -> None` — `fact_claim_lifecycle` columns `claim_id`, `policy_id`, `reported_at`, `first_paid_at`, `latest_reserve`, `total_paid`, `status`, `batch_id`. `status` is `closed` when a `closed` movement exists, otherwise `open`. `latest_reserve` is the latest `reserve` movement, not the sum.
- `build_loss_ratio(con, batch_id: str) -> None` — `mart_loss_ratio` columns `policy_id`, `earned_amount`, `incurred_amount`, `loss_ratio`, `batch_id`. Incurred is total paid plus latest reserve.
