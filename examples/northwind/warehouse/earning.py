"""Earn written premium over each policy term, day by day, with endorsements and cancellations.

Every accepted ``new`` or ``endorsement`` transaction becomes a layer that earns the same
amount on each day it covers. A cancellation cuts every layer of the policy short. Money is
rounded on the running total, never per month, so the months of a layer add up to exactly
what the layer earned.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import duckdb

from warehouse.quarantine import Reject, quarantine
from warehouse.sqlutil import ident

SOURCE = "premium_txn"
CENT = Decimal("0.01")


@dataclass
class Layer:
    txn_id: str
    policy_id: str
    currency_code: str
    amount: Decimal
    earn_from: date
    term_end: date
    earn_to: date

    @property
    def layer_days(self) -> int:
        return (self.term_end - self.earn_from).days

    @property
    def earned_days(self) -> int:
        return (self.earn_to - self.earn_from).days


def _earned(layer: Layer, days: int) -> Decimal:
    """Money earned after ``days`` days of cover. Ties round away from zero."""
    days = max(0, min(days, layer.earned_days))
    return (layer.amount * days / layer.layer_days).quantize(CENT, rounding=ROUND_HALF_UP)


def _next_month(day: date) -> date:
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def _ensure_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fact_premium_layer (
            txn_id VARCHAR, policy_id VARCHAR, currency_code VARCHAR, amount DECIMAL(18,2),
            earn_from DATE, earn_to DATE, layer_days INTEGER, earned_days INTEGER,
            earned_amount DECIMAL(18,2), return_amount DECIMAL(18,2), batch_id VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS fact_earned_premium_month (
            policy_id VARCHAR, month_end DATE, currency_code VARCHAR,
            earned_amount DECIMAL(18,2), batch_id VARCHAR
        )
        """
    )


def _accepted_layers(con: duckdb.DuckDBPyConnection, source_table: str, batch_id: str) -> tuple[list[Layer], int]:
    rows = con.execute(
        f"""
        SELECT txn_id, policy_id, txn_type, CAST(effective_date AS DATE), TRY_CAST(term_start AS DATE),
               TRY_CAST(term_end AS DATE), TRY_CAST(NULLIF(CAST(amount AS VARCHAR), '') AS DECIMAL(18,2)),
               currency_code
        FROM {ident(source_table)}
        ORDER BY txn_id
        """
    ).fetchall()
    rejected = 0

    def reject(txn_id: str, rule_id: str, reason: str) -> None:
        nonlocal rejected
        quarantine(con, Reject(record_key=txn_id, rule_id=rule_id, reason=reason, source=SOURCE, batch_id=batch_id))
        rejected += 1

    terms: dict[str, tuple[date, date, str]] = {}
    layers: list[Layer] = []
    later: list[tuple] = []
    for txn_id, policy_id, txn_type, effective, term_start, term_end, amount, currency in rows:
        if txn_type not in {"new", "endorsement", "cancel"}:
            reject(txn_id, "earning_bad_type", f"unknown txn_type {txn_type}")
        elif txn_type != "new":
            later.append((txn_id, policy_id, txn_type, effective, amount, currency))
        elif term_start is None or term_end is None or term_end <= term_start:
            reject(txn_id, "earning_term_invalid", "term_end must be after term_start")
        elif policy_id in terms:
            reject(txn_id, "earning_duplicate_new", f"policy {policy_id} already has a new transaction")
        else:
            terms[policy_id] = (term_start, term_end, currency)
            layers.append(Layer(txn_id, policy_id, currency, amount, term_start, term_end, term_end))

    cancels: dict[str, date] = {}
    valid: list[tuple] = []
    for txn_id, policy_id, txn_type, effective, amount, currency in later:
        if policy_id not in terms:
            reject(txn_id, "earning_no_policy", f"policy {policy_id} has no accepted new transaction")
            continue
        term_start, term_end, term_currency = terms[policy_id]
        if effective < term_start or effective >= term_end:
            reject(txn_id, "earning_outside_term", "effective_date is outside the policy term")
        elif txn_type == "endorsement" and currency != term_currency:
            reject(txn_id, "earning_currency_mismatch", f"policy {policy_id} is in {term_currency}")
        else:
            valid.append((txn_id, policy_id, txn_type, effective, amount, currency))
            if txn_type == "cancel" and (policy_id not in cancels or effective < cancels[policy_id]):
                cancels[policy_id] = effective

    winners: set[str] = set()
    for txn_id, policy_id, txn_type, effective, amount, currency in valid:
        cancelled_on = cancels.get(policy_id)
        if txn_type == "cancel":
            if effective == cancelled_on and policy_id not in winners:
                winners.add(policy_id)
            else:
                reject(txn_id, "earning_after_cancel", f"policy {policy_id} is already cancelled")
        elif cancelled_on is not None and effective >= cancelled_on:
            reject(txn_id, "earning_after_cancel", f"policy {policy_id} was cancelled on {cancelled_on}")
        else:
            term_end = terms[policy_id][1]
            layers.append(Layer(txn_id, policy_id, currency, amount, effective, term_end, term_end))
    for layer in layers:
        cancelled_on = cancels.get(layer.policy_id)
        if cancelled_on is not None:
            layer.earn_to = cancelled_on
    return layers, rejected


def build_earned_premium(
    con: duckdb.DuckDBPyConnection, batch_id: str, *, source_table: str = "stg_premium_txn"
) -> dict[str, int]:
    """Rebuild the premium layers and the monthly earned premium. Safe to run again."""
    _ensure_tables(con)
    layers, rejected = _accepted_layers(con, source_table, batch_id)
    months: dict[tuple[str, date, str], Decimal] = {}
    con.execute("BEGIN")
    try:
        con.execute("DELETE FROM fact_premium_layer")
        con.execute("DELETE FROM fact_earned_premium_month")
        for layer in sorted(layers, key=lambda item: item.txn_id):
            earned = _earned(layer, layer.earned_days)
            con.execute(
                "INSERT INTO fact_premium_layer VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    layer.txn_id,
                    layer.policy_id,
                    layer.currency_code,
                    layer.amount,
                    layer.earn_from,
                    layer.earn_to,
                    layer.layer_days,
                    layer.earned_days,
                    earned,
                    layer.amount - earned,
                    batch_id,
                ],
            )
            start, before = layer.earn_from, Decimal("0")
            while start < layer.earn_to:
                following = _next_month(start)
                running = _earned(layer, (min(following, layer.earn_to) - layer.earn_from).days)
                key = (layer.policy_id, following - timedelta(days=1), layer.currency_code)
                months[key] = months.get(key, Decimal("0")) + running - before
                start, before = following, running
        for (policy_id, month_end, currency), amount in sorted(months.items()):
            con.execute(
                "INSERT INTO fact_earned_premium_month VALUES (?, ?, ?, ?, ?)",
                [policy_id, month_end, currency, amount, batch_id],
            )
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {"layers": len(layers), "rejected": rejected, "months": len(months)}


def build_unearned(con: duckdb.DuckDBPyConnection, as_of: str) -> int:
    """Rebuild ``mart_unearned_premium`` for one valuation date. ``as_of`` itself counts as earned."""
    _ensure_tables(con)
    valuation = date.fromisoformat(as_of)
    rows = con.execute(
        "SELECT txn_id, policy_id, currency_code, amount, earn_from, earn_to, layer_days FROM fact_premium_layer"
    ).fetchall()
    totals: dict[tuple[str, str], list[Decimal]] = {}
    for txn_id, policy_id, currency, amount, earn_from, earn_to, layer_days in rows:
        layer = Layer(txn_id, policy_id, currency, amount, earn_from, earn_from + timedelta(days=layer_days), earn_to)
        written = _earned(layer, layer.earned_days)
        to_date = _earned(layer, (valuation - earn_from).days + 1)
        entry = totals.setdefault((policy_id, currency), [Decimal("0"), Decimal("0")])
        entry[0] += written
        entry[1] += to_date
    con.execute(
        """
        CREATE OR REPLACE TABLE mart_unearned_premium (
            policy_id VARCHAR, currency_code VARCHAR, as_of DATE, written_amount DECIMAL(18,2),
            earned_to_date DECIMAL(18,2), unearned_amount DECIMAL(18,2)
        )
        """
    )
    for (policy_id, currency), (written, to_date) in sorted(totals.items()):
        con.execute(
            "INSERT INTO mart_unearned_premium VALUES (?, ?, ?, ?, ?, ?)",
            [policy_id, currency, valuation, written, to_date, written - to_date],
        )
    return len(totals)
