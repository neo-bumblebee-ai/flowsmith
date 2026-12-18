---
id: staging_ingest
title: Stage Northwind extracts with schema checks
skills:
  - python-pipeline
  - pytest-writer
sample_sql: SELECT count(*) AS n FROM read_csv_auto('data/policyholders.csv')
---

# Stage the Northwind Assurance extracts

Northwind Assurance is a fictional property, casualty, and trade-credit insurer. The source files in `data/` are synthetic.

## Contract

Add `warehouse/staging.py` (and `warehouse/sqlutil.py` if identifiers need a guard).

- `stage_all(con, data_dir)` loads each known CSV into `stg_<name>` using `all_varchar`.
- `check_schema` / `stage_file` raise `ValueError` whose message contains `missing columns` when a required column is absent.
- Required families: policyholders, buyers, credit limits, policies, products, brokers, countries, currencies, premiums, claims, credit decisions, and monthly exposure.

## Acceptance

- The policyholder extract stages 5 rows.
- A premiums file without `written_amount` is rejected.

## Interface contract

The pytest fixtures provide `data_dir`. They do not provide `warehouse/sqlutil.py`. This spec creates both modules below. A later spec must not rewrite `warehouse/sqlutil.py` or `warehouse/staging.py` when those files are already in the workspace.

### warehouse/sqlutil.py

This spec creates this file. It is not already in the workspace.

- `connect(db_path: Path) -> duckdb.DuckDBPyConnection` — open a DuckDB file at `db_path`, creating parent directories. `db_path` is a `pathlib.Path`.
- `ident(name: str) -> str` — return `name` when it is a plain identifier, otherwise raise `ValueError`.
- `table_exists(con, name: str) -> bool` — true when `information_schema.tables` has `table_name` equal to `name`.

### warehouse/staging.py

This spec creates this file.

- `SCHEMAS: dict[str, list[str]]` — map each extract stem to the required header columns. The CSV path is `data_dir / f"{stem}.csv"`. extract name: policyholders, buyers, credit_limits, policies, products, brokers, countries, currencies, premiums, claims, credit_decisions, exposure_month. Columns, in order, are the headers of those files: policyholders: policyholder_id, name, country_code, updated_at. buyers: buyer_id, legal_name, country_code, industry, risk_grade, updated_at. credit_limits: limit_id, buyer_id, policyholder_id, approved_amount, currency_code, updated_at. policies: policy_id, policyholder_id, product_code, broker_id, currency_code, status, inception_date, updated_at. products: product_code, line_of_business. brokers: broker_id, name, country_code. countries: country_code, name, region. currencies: currency_code, name. premiums: premium_id, policy_id, posted_at, written_amount, earned_amount, currency_code. claims: claim_txn_id, claim_id, policy_id, txn_type, amount, txn_at. credit_decisions: decision_id, buyer_id, policyholder_id, requested_amount, approved_amount, decision_type, decision_date, reason. exposure_month: month_end, policyholder_id, buyer_id, policy_id, approved_limit, utilized_amount, currency_code, over_limit_flag.
- `check_schema(table: str, csv_path: Path) -> list[str]` — return the required columns for `table`. Compare them to the CSV header. If any required column is absent, raise `ValueError` and put the text `missing columns` in the message.
- `stage_file(con, table: str, csv_path: Path, *, mode: str = "replace", staging_name: str | None = None) -> int` — `mode` and `staging_name` are keyword-only. Default `mode` is `"replace"`. Default `staging_name` is `None`. Call `check_schema` first. Load with `read_csv_auto(path, header=true, all_varchar=true)` into `stg_<table>`, or into `staging_name` when it is set. `mode="append"` inserts when that table already exists. Return the row count of the staging table.
- `stage_all(con, data_dir: Path) -> dict[str, int]` — for each SCHEMAS key, if `data_dir / f"{key}.csv"` exists, call `stage_file` and store the count under that key. Keys include `policyholders`, `buyers`, `premiums`, and `credit_decisions`. Do not invent a different file name.
