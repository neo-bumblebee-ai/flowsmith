---
id: reporting
title: Reporting marts and one export on top of the facts and dimensions
skills:
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/premiums.csv')
---

# Reporting

The warehouse loads every day, but nothing is shaped for a report yet. Add the reporting layer: four marts that a dashboard can read without joins, and one export that returns them as plain rows.

## Rules

- Rebuild every mart in full on each refresh, inside one transaction. A second refresh with no new data gives the same rows.
- Never add amounts across currencies. Every mart with money keeps `currency_code` in its grain.
- `mart_premium_month`: one row per month end, product and currency, from `fact_premium`, with the product's line of business, the written and earned amounts, and the number of premiums. The month end is the last day of the month of `posted_at`.
- `mart_claim_status`: one row per claim from `fact_claim_lifecycle`, with the product and currency of the claim's current policy, its status, latest reserve, total paid, and the days from reported to first payment (null when nothing has been paid).
- `mart_credit_watchlist`: one row per policyholder and buyer, taken from that pair's own latest month in `fact_credit_exposure_month` (two pairs can have different latest months), with risk grade, limit, utilised amount, utilisation and the over-limit flag.
- `mart_load_health`: one row per batch in `batch_control`, with the number of steps that succeeded and failed, the data-quality rules run, the failed block and warn rules, the open rejects, the open late-arriving records, and the schema-drift warnings and blocks. An audit table that does not exist yet counts as zero.

## Interface contract

Depends on `warehouse.daily.run_daily` and `DEMO_INBOX`, and `warehouse.sqlutil`. Those files are already in the workspace. Do not rewrite them. This spec adds one module.

### warehouse/reporting.py

- `MARTS: tuple[str, ...]` — the four mart names, in the order above.
- `build_reports(con: duckdb.DuckDBPyConnection) -> dict[str, int]` — rebuild the four marts and return the row count of each, keyed by mart name.
- `export_report(con: duckdb.DuckDBPyConnection) -> dict` — return one key per mart holding its rows as a list of dicts, plus `totals_by_currency`.
- `main(argv: list[str] | None = None) -> int` — command line: `--db`, `--out` to write the export as JSON, and `--demo`, which runs the sample daily load in a temporary folder first.

Export shape:

- Rows are ordered: `mart_premium_month` by month end, product, currency; `mart_claim_status` by claim; `mart_credit_watchlist` by utilisation, highest first; `mart_load_health` by batch.
- The value under `totals_by_currency` is a list with one dict per currency, ordered by currency: `currency_code`, `written_amount`, `earned_amount`, `total_paid`, and `open_reserve` (the latest reserve of claims that are not closed). Amounts are decimals.

Tables:

- `mart_premium_month`: `month_end`, `product_code`, `line_of_business`, `currency_code`, `written_amount`, `earned_amount`, `premium_count`.
- `mart_claim_status`: `claim_id`, `policy_id`, `product_code`, `currency_code`, `status`, `latest_reserve`, `total_paid`, `days_to_first_payment`.
- `mart_credit_watchlist`: `policyholder_id`, `buyer_id`, `month_end`, `risk_grade`, `currency_code`, `approved_limit`, `utilized_amount`, `utilization_pct`, `over_limit_flag`.
- `mart_load_health`: `batch_id`, `steps_succeeded`, `steps_failed`, `dq_rules`, `dq_block_failures`, `dq_warn_failures`, `open_rejects`, `open_late`, `drift_warned`, `drift_blocked`.
- Money columns are `DECIMAL(18,2)`.
- After the sample daily load (batch id `2024-12-31`, the five sample inbox files) the marts hold 4, 2, 2 and 2 rows. Written premium is 22000.00 USD and 13000.00 EUR. Claim `CLM001` took 61 days to its first payment.
