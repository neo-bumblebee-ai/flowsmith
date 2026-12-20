---
id: earned_premium
title: Earn premium day by day across endorsements and cancellations
skills:
  - python-pipeline
  - sql-quality
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/premium_txn.csv')
---

# Earned premium

Written premium is not income on the day it is written. It is earned a little each day the policy gives cover. Build the earning schedule from a feed of premium transactions, and the unearned balance at any date.

## Layers

- A transaction has `txn_id`, `policy_id`, `txn_type` (`new`, `endorsement`, or `cancel`), `effective_date`, `term_start`, `term_end`, `amount`, and `currency_code`. Only a `new` transaction carries `term_start` and `term_end`. Only `new` and `endorsement` carry an `amount`. Blank values are empty strings.
- A policy term runs from `term_start` up to, but not including, `term_end`. A term from 2024-01-01 to 2025-01-01 is 366 days.
- An accepted `new` transaction is a layer that earns from `term_start` to `term_end`. An accepted `endorsement` is a layer that earns from its `effective_date` to the policy's `term_end`. An endorsement amount can be negative.
- A layer earns the same amount every day. `layer_days` is the number of days from the layer's start to `term_end`.
- A `cancel` stops cover at the start of its `effective_date`. Every layer of that policy then earns only up to that date. `earn_to` is the cancel date for a cancelled policy and `term_end` otherwise. `earned_days` is the number of days from the layer's start to `earn_to`. A cancel on `term_start` is allowed: every layer then earns zero days.

## Rounding

- Money has two decimals. A tie rounds away from zero: 0.025 becomes 0.03 and -0.025 becomes -0.03.
- Round the running total, never one period on its own. The amount a layer has earned after `n` days is `amount * n / layer_days`, rounded. The amount earned in a month is the rounded running total at the end of that month minus the rounded running total at the end of the month before.
- `earned_amount` of a layer is its rounded running total after `earned_days`. `return_amount` is `amount` minus `earned_amount`. So the months of a layer always add up to exactly its `earned_amount`.

## Rejects

Reject a transaction with `warehouse.quarantine.quarantine`, using `source` `premium_txn`, the `txn_id` as `record_key`, and one of these rule ids. Check them in this order and stop at the first that applies.

1. `earning_bad_type`: `txn_type` is not one of the three types.
2. `earning_term_invalid`: a `new` transaction whose `term_end` is not after its `term_start`, or with a blank term date.
3. `earning_duplicate_new`: a valid `new` transaction for a policy that already has one. The one with the smallest `txn_id` is kept.
4. `earning_no_policy`: an `endorsement` or `cancel` for a policy with no accepted `new` transaction.
5. `earning_outside_term`: an `endorsement` or `cancel` whose `effective_date` is before `term_start`, or on or after `term_end`.
6. `earning_currency_mismatch`: an `endorsement` whose currency differs from the policy's `new` transaction.
7. `earning_after_cancel`: of the cancels that passed the checks above, the earliest `effective_date` wins, and the smallest `txn_id` wins a tie. Every other cancel for that policy is rejected with this rule. So is an endorsement whose `effective_date` is on or after the winning cancel date.

The order of rows in the feed does not matter. A rejected transaction never becomes a layer and never cancels a policy.

## Outputs

- `fact_premium_layer` has one row per accepted layer.
- `fact_earned_premium_month` has one row per policy and month end, adding up the layers of that policy. A month has a row when any layer of the policy earns at least one day in it, even when the amounts add up to zero. A layer with zero earned days adds no month.
- Every run rebuilds both tables in full from the feed and stamps the rows with the run's `batch_id`. Running again with the same feed gives the same rows and does not add a second open reject for the same transaction.
- `mart_unearned_premium` is rebuilt for one valuation date, with one row per policy that has a layer. Rows from an earlier valuation date do not remain. The valuation date itself counts as an earned day. For each layer, earned to date is the rounded running total after the days from the layer's start through the valuation date, never less than zero days and never more than `earned_days`. `written_amount` is the sum of the layers' `earned_amount` (what the layers earn in the end, after any cancellation), not the sum of `amount`. `earned_to_date` is the sum of the layers' earned to date, and `unearned_amount` is the difference.

## Interface contract

Depends on `warehouse.quarantine` (`Reject`, `quarantine`) and `warehouse.sqlutil`. Those files are already in the workspace. Do not rewrite them. This spec adds one module.

### warehouse/earning.py

- `build_earned_premium(con, batch_id: str, *, source_table: str = "stg_premium_txn") -> dict[str, int]` — rebuild `fact_premium_layer` and `fact_earned_premium_month` from the feed in `source_table`. Return a dict with exactly the keys `layers`, `rejected`, and `months`: the accepted layers, the transactions rejected in this run, and the rows written to `fact_earned_premium_month`.
- `build_unearned(con, as_of: str) -> int` — rebuild `mart_unearned_premium` from `fact_premium_layer` for the valuation date `as_of` (`YYYY-MM-DD`). Return the number of rows.

Tables and columns:

- `stg_premium_txn` columns: `txn_id`, `policy_id`, `txn_type`, `effective_date`, `term_start`, `term_end`, `amount`, `currency_code`. Every value is varchar in staging.
- `fact_premium_layer` columns: `txn_id`, `policy_id`, `currency_code`, `amount`, `earn_from`, `earn_to`, `layer_days`, `earned_days`, `earned_amount`, `return_amount`, `batch_id`. Dates are `DATE`, day counts are integers, and money is `DECIMAL(18,2)`.
- `fact_earned_premium_month` columns: `policy_id`, `month_end`, `currency_code`, `earned_amount`, `batch_id`. `month_end` is the last day of the month, as a `DATE`.
- `mart_unearned_premium` columns: `policy_id`, `currency_code`, `as_of`, `written_amount`, `earned_to_date`, `unearned_amount`.
- Sample feed: `data/premium_txn.csv`. One run returns `layers` 6, `rejected` 8, `months` 20. Policy `EP005` (333.33 over 92 days from 2024-11-10) earns 76.09, 112.31, 112.32 and 32.61 in its four months. Policy `EP002` is cancelled on 2024-05-10 and its two layers earn 280.22 and -25.81.
