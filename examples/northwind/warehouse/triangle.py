"""Paid-loss development triangle, age-to-age factors, and projected ultimate losses.

Claims are grouped by the month they were reported (the origin month). Payments are placed by
how many months after the origin they were made (the development month). The triangle is
dense: every origin month and development month up to the valuation date has a cell, even
when nothing was paid.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import duckdb

from warehouse.sqlutil import ident

CENT = Decimal("0.01")
FOUR = Decimal("0.0001")


def _month_index(day: date) -> int:
    return day.year * 12 + day.month - 1


def _month_start(index: int) -> date:
    return date(index // 12, index % 12 + 1, 1)


def _create_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE OR REPLACE TABLE mart_loss_triangle (
            origin_month DATE, dev_month INTEGER, incremental_paid DECIMAL(18,2),
            cumulative_paid DECIMAL(18,2), paid_claims INTEGER
        )
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE mart_loss_development (
            dev_month INTEGER, origins INTEGER, from_paid DECIMAL(18,2), to_paid DECIMAL(18,2),
            factor DECIMAL(18,4)
        )
        """
    )
    con.execute(
        """
        CREATE OR REPLACE TABLE mart_loss_ultimate (
            origin_month DATE, latest_dev INTEGER, paid_to_date DECIMAL(18,2), cdf DECIMAL(18,4),
            ultimate DECIMAL(18,2), ibnr DECIMAL(18,2)
        )
        """
    )


def build_triangle(con: duckdb.DuckDBPyConnection, as_of: str, *, source_table: str = "fact_claim") -> dict[str, int]:
    """Rebuild the triangle, the development factors and the ultimates as of one valuation date."""
    valuation = date.fromisoformat(as_of)
    last = _month_index(valuation)
    rows = con.execute(
        f"""
        SELECT claim_id, txn_type, CAST(amount AS DECIMAL(18,2)), CAST(txn_at AS DATE)
        FROM {ident(source_table)}
        WHERE CAST(txn_at AS DATE) <= CAST(? AS DATE)
        """,
        [as_of],
    ).fetchall()
    _create_tables(con)

    origin: dict[str, int] = {}
    seen: set[str] = set()
    for claim_id, txn_type, _, txn_at in rows:
        seen.add(claim_id)
        if txn_type == "reported":
            origin[claim_id] = min(origin.get(claim_id, _month_index(txn_at)), _month_index(txn_at))
    counts = {"claims": len(origin), "skipped": len(seen - set(origin)), "cells": 0, "factors": 0}
    if not origin:
        return counts

    paid: dict[tuple[int, int], Decimal] = {}
    first_paid: dict[str, int] = {}
    for claim_id, txn_type, amount, txn_at in rows:
        if txn_type != "paid" or claim_id not in origin:
            continue
        dev = max(0, _month_index(txn_at) - origin[claim_id])
        key = (origin[claim_id], dev)
        paid[key] = paid.get(key, Decimal("0")) + amount
        first_paid[claim_id] = min(first_paid.get(claim_id, dev), dev)

    cumulative: dict[tuple[int, int], Decimal] = {}
    first = min(origin.values())
    for month in range(first, last + 1):
        running = Decimal("0")
        for dev in range(last - month + 1):
            step = paid.get((month, dev), Decimal("0"))
            running += step
            cumulative[(month, dev)] = running
            claims_paid = sum(1 for claim, at in first_paid.items() if origin[claim] == month and at <= dev)
            con.execute(
                "INSERT INTO mart_loss_triangle VALUES (?, ?, ?, ?, ?)",
                [_month_start(month), dev, step, running, claims_paid],
            )
            counts["cells"] += 1

    factors: dict[int, Decimal | None] = {}
    for dev in range(last - first):
        months = [month for month in range(first, last + 1) if (month, dev + 1) in cumulative]
        from_paid = sum((cumulative[(month, dev)] for month in months), Decimal("0"))
        to_paid = sum((cumulative[(month, dev + 1)] for month in months), Decimal("0"))
        factor = None if from_paid == 0 else (to_paid / from_paid).quantize(FOUR, rounding=ROUND_HALF_UP)
        factors[dev] = factor
        con.execute(
            "INSERT INTO mart_loss_development VALUES (?, ?, ?, ?, ?)", [dev, len(months), from_paid, to_paid, factor]
        )
        counts["factors"] += 1

    for month in range(first, last + 1):
        latest = last - month
        to_date = cumulative[(month, latest)]
        product = Decimal("1")
        for dev in range(latest, last - first):
            product *= factors[dev] if factors[dev] is not None else Decimal("1")
        cdf = product.quantize(FOUR, rounding=ROUND_HALF_UP)
        ultimate = (to_date * cdf).quantize(CENT, rounding=ROUND_HALF_UP)
        con.execute(
            "INSERT INTO mart_loss_ultimate VALUES (?, ?, ?, ?, ?, ?)",
            [_month_start(month), latest, to_date, cdf, ultimate, ultimate - to_date],
        )
    return counts
