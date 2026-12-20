---
id: loss_triangle
title: Build a paid-loss triangle and project ultimate losses
skills:
  - python-pipeline
  - sql-quality
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/triangle_claims.csv')
---

# Loss triangle

Claims keep paying out for months after they are reported. Actuaries line the payments up by age, measure how much each age grows into the next, and use that growth to project what the newer months will finally cost. This spec builds that picture for one valuation date.

## Which rows count

- Read claim transactions from the source table. Use only rows dated on or before the valuation date `as_of`. Compare dates, not times: a row at 23:30 on the valuation date counts.
- A claim's **origin month** is the calendar month of its earliest `reported` row.
- A claim that has rows on or before `as_of` but no `reported` row among them is skipped. Count each such claim once in `skipped`. A claim whose rows are all after `as_of` is not counted anywhere.
- Only `paid` rows are payments. Amounts can be negative (a recovery). Every other transaction type is ignored after the origin month is known.

## The triangle

- A payment's **development month** is the number of calendar months from the origin month to the month of the payment. A payment in the origin month is development month 0. A payment dated before the origin month also goes to development month 0.
- The triangle is dense. It has one row for every origin month from the earliest origin month to the month of `as_of`, including months in which no claim was reported, and for every development month from 0 to the number of months between that origin month and the month of `as_of`.
- `incremental_paid` is the amount paid in that cell. `cumulative_paid` is the total paid from development month 0 up to and including that cell.
- `paid_claims` is the number of claims of that origin month with at least one `paid` row at or before that development month.

## Development factors

For each development month `d` that has a next one in the triangle, take the origin months that have a cell at `d + 1`. Months with no claims are included.

- `origins` is how many such origin months there are.
- `from_paid` is the sum of their `cumulative_paid` at `d`, and `to_paid` is the sum at `d + 1`.
- `factor` is `to_paid / from_paid`, rounded to 4 decimal places. When `from_paid` is 0 the factor is null.

## Ultimates

One row per origin month in the triangle.

- `latest_dev` is its last development month, and `paid_to_date` is its `cumulative_paid` there.
- `cdf` is the product of the stored, already rounded factors for development months `latest_dev` and later, with a null factor counted as 1. Round the product to 4 decimal places. The oldest origin month has no later factor, so its `cdf` is 1.0000.
- `ultimate` is `paid_to_date` times the rounded `cdf`, rounded to cents. `ibnr` is `ultimate - paid_to_date`.

## Rounding and rebuilds

- All rounding is half away from zero, done on exact decimals. 158.265 becomes 158.27. Do not use binary floating point for money or factors.
- Every call rebuilds all three tables from scratch for its own `as_of`. Rows from an earlier call never remain. When no claim has an origin month, all three tables exist and are empty.

## Interface contract

Depends on `warehouse.sqlutil.ident`. That file is already in the workspace. Do not rewrite it. This spec adds one module.

### warehouse/triangle.py

- `build_triangle(con, as_of: str, *, source_table: str = "fact_claim") -> dict[str, int]` — rebuild the three tables for the valuation date `as_of` (`YYYY-MM-DD`). Return a dict with exactly the keys `claims`, `skipped`, `cells`, and `factors`: the claims that have an origin month, the claims skipped, the rows written to `mart_loss_triangle`, and the rows written to `mart_loss_development`.

Tables and columns:

- The table named by `source_table` has at least `claim_id`, `txn_type`, `amount`, and `txn_at`. `amount` can be any numeric type and `txn_at` can be a date or a timestamp. Other columns are ignored.
- `mart_loss_triangle` columns: `origin_month`, `dev_month`, `incremental_paid`, `cumulative_paid`, `paid_claims`.
- `mart_loss_development` columns: `dev_month`, `origins`, `from_paid`, `to_paid`, `factor`.
- `mart_loss_ultimate` columns: `origin_month`, `latest_dev`, `paid_to_date`, `cdf`, `ultimate`, `ibnr`.
- Types: `origin_month` is a `DATE`, the first day of the month. `dev_month`, `latest_dev`, `origins` and `paid_claims` are integers. Money is `DECIMAL(18,2)`. `factor` and `cdf` are `DECIMAL(18,4)`.
- Sample feed: `data/triangle_claims.csv`, loaded as `fact_claim`. At `as_of` 2024-06-30 one run returns `claims` 7, `skipped` 1, `cells` 21, `factors` 5. The factor from development month 0 to 1 is 2.3750 over 5 origin months. Origin month 2024-04 has paid 150.00, `cdf` 1.0551, `ultimate` 158.27 and `ibnr` 8.27.
