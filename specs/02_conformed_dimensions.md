---
id: conformed_dimensions
title: Conformed dimensions, including SCD2 parties and credit limits
skills:
  - sql-quality
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/buyers.csv')
---

# Conform the dimensions

Build a star-schema dimension layer in `warehouse/dims.py`.

## Dimensions

- Static: `dim_country`, `dim_currency`, `dim_product`, `dim_broker`.
- `dim_date` for every day in 2024 (366 rows; 2024 is a leap year).
- SCD2: `dim_policyholder`, `dim_buyer` (country, industry, risk grade), `dim_policy`, `dim_credit_limit` (approved amount history).

## Rules

- `effective_to` is the next version's `effective_from`. Current rows have a null end and `is_current`.
- Ranges for one business key must not overlap.
- `lookup_as_of` returns the version effective at a timestamp. A policyholder lookup uses the country that was current on that date, not whichever row is current today.

## Interface contract

Depends on `warehouse.sqlutil.connect` and `warehouse.staging.stage_all` from the staging spec. Those files are already in the workspace. Do not rewrite `warehouse/sqlutil.py` or `warehouse/staging.py`. This spec adds `warehouse/dims.py`.

### warehouse/dims.py

- `build_dimensions(con) -> None` — rebuild every conformed table from the `stg_*` tables.
- `build_scd2(con, *, source: str, key: str, attrs: list[str], dest: str, sk: str, when: str = "updated_at") -> None` — SCD2 table. `effective_to` is the next `effective_from`. The current row has null `effective_to` and `is_current` true.
- `lookup_as_of(con, table: str, natural_key: str, natural_value: str, as_of: str, columns: list[str]) -> tuple | None` — one version where `as_of >= effective_from` and (`effective_to` is null or `as_of < effective_to`). Return the requested columns in order, or None.
- `scd2_overlap_count(con, table: str, key: str) -> int` — count of version pairs for `key` whose half-open ranges overlap. A well-built dimension returns zero.

Tables and columns the warehouse reads after this step:

- `dim_date.date_key` covers every calendar day of 2024, including the leap day.
- `dim_country` has `country_code`, `name`, `region`.
- `dim_currency` has `currency_code`, `name`.
- `dim_product` has `product_sk`, `product_code`, `line_of_business`.
- `dim_broker` has `broker_sk`, `broker_id`, `name`, `country_code`.
- `dim_policyholder` has `policyholder_sk`, `policyholder_id`, `name`, `country_code`, `effective_from`, `effective_to`, `is_current`.
- `dim_buyer` has `buyer_sk`, `buyer_id`, `legal_name`, `country_code`, `industry`, `risk_grade`, `effective_from`, `effective_to`, `is_current`.
- `dim_policy` has `policy_sk`, `policy_id`, `policyholder_id`, `product_code`, `broker_id`, `currency_code`, `status`, `inception_date`, `effective_from`, `effective_to`, `is_current`.
- `dim_credit_limit` has `credit_limit_sk`, `limit_id`, `buyer_id`, `policyholder_id`, `approved_amount`, `currency_code`, `effective_from`, `effective_to`, `is_current`.
- Credit limit CL001 moves from 100000 to 150000. The later row is current.
