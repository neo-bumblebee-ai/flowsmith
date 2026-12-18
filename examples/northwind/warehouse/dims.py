"""Conformed dimensions, including SCD2 history for parties, policies, and limits."""

from __future__ import annotations

import duckdb

from warehouse.sqlutil import ident

_AS_OF_SENTINEL = "TIMESTAMP '9999-12-31'"


def build_scd2(
    con: duckdb.DuckDBPyConnection,
    *,
    source: str,
    key: str,
    attrs: list[str],
    dest: str,
    sk: str,
    when: str = "updated_at",
) -> None:
    """Build an SCD2 table. Versions meet at boundaries and do not overlap.

    ``effective_to`` of a version is the next version's ``effective_from``.
    The current version has a null ``effective_to``.
    """
    source_name = ident(source)
    key_name = ident(key)
    dest_name = ident(dest)
    sk_name = ident(sk)
    when_name = ident(when)
    attr_sql = ", ".join(ident(column) for column in attrs)
    con.execute(
        f"""
        CREATE OR REPLACE TABLE {dest_name} AS
        WITH ranked AS (
            SELECT
                {key_name},
                {attr_sql},
                CAST({when_name} AS TIMESTAMP) AS effective_from,
                LEAD(CAST({when_name} AS TIMESTAMP)) OVER (
                    PARTITION BY {key_name}
                    ORDER BY CAST({when_name} AS TIMESTAMP)
                ) AS effective_to
            FROM {source_name}
        )
        SELECT
            ROW_NUMBER() OVER (ORDER BY {key_name}, effective_from) AS {sk_name},
            {key_name},
            {attr_sql},
            effective_from,
            effective_to,
            effective_to IS NULL AS is_current
        FROM ranked
        """
    )


def build_dimensions(con: duckdb.DuckDBPyConnection) -> None:
    """Rebuild every conformed dimension from the current staging tables."""
    con.execute(
        """
        CREATE OR REPLACE TABLE dim_country AS
        SELECT country_code, name, region FROM stg_countries
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE dim_currency AS
        SELECT currency_code, name FROM stg_currencies
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE dim_product AS
        SELECT
            ROW_NUMBER() OVER (ORDER BY product_code) AS product_sk,
            product_code,
            line_of_business
        FROM stg_products
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE dim_broker AS
        SELECT
            ROW_NUMBER() OVER (ORDER BY broker_id) AS broker_sk,
            broker_id,
            name,
            country_code
        FROM stg_brokers
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE dim_date AS
        SELECT
            d::DATE AS date_key,
            year(d) AS calendar_year,
            month(d) AS calendar_month,
            day(d) AS calendar_day
        FROM generate_series(DATE '2024-01-01', DATE '2024-12-31', INTERVAL 1 DAY) AS t(d)
        """
    )
    build_scd2(
        con,
        source="stg_policyholders",
        key="policyholder_id",
        attrs=["name", "country_code"],
        dest="dim_policyholder",
        sk="policyholder_sk",
    )
    build_scd2(
        con,
        source="stg_buyers",
        key="buyer_id",
        attrs=["legal_name", "country_code", "industry", "risk_grade"],
        dest="dim_buyer",
        sk="buyer_sk",
    )
    build_scd2(
        con,
        source="stg_policies",
        key="policy_id",
        attrs=[
            "policyholder_id",
            "product_code",
            "broker_id",
            "currency_code",
            "status",
            "inception_date",
        ],
        dest="dim_policy",
        sk="policy_sk",
    )
    build_scd2(
        con,
        source="stg_credit_limits",
        key="limit_id",
        attrs=["buyer_id", "policyholder_id", "approved_amount", "currency_code"],
        dest="dim_credit_limit",
        sk="credit_limit_sk",
    )


def lookup_as_of(
    con: duckdb.DuckDBPyConnection,
    table: str,
    natural_key: str,
    natural_value: str,
    as_of: str,
    columns: list[str],
) -> tuple | None:
    """Return one dimension version effective at ``as_of``, or None."""
    table_name = ident(table)
    key_name = ident(natural_key)
    selected = ", ".join(ident(column) for column in columns)
    return con.execute(
        f"""
        SELECT {selected}
        FROM {table_name}
        WHERE {key_name} = ?
          AND CAST(? AS TIMESTAMP) >= effective_from
          AND (
                effective_to IS NULL
                OR CAST(? AS TIMESTAMP) < effective_to
          )
        """,
        [natural_value, as_of, as_of],
    ).fetchone()


def scd2_overlap_count(con: duckdb.DuckDBPyConnection, table: str, key: str) -> int:
    """Count version pairs whose half-open effective ranges overlap."""
    table_name = ident(table)
    key_name = ident(key)
    row = con.execute(
        f"""
        SELECT COUNT(*) FROM (
            SELECT a.{key_name}
            FROM {table_name} AS a
            JOIN {table_name} AS b
              ON a.{key_name} = b.{key_name}
             AND a.effective_from < b.effective_from
             AND a.effective_from < COALESCE(b.effective_to, {_AS_OF_SENTINEL})
             AND b.effective_from < COALESCE(a.effective_to, {_AS_OF_SENTINEL})
        )
        """
    ).fetchone()
    return int(row[0]) if row else 0
